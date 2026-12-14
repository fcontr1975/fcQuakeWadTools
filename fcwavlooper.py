# This is a simple utility that will process any wav file and output a version of it that is 100% compatible with modern quake engines by adding loop point metadata to WAV files, downmixing to mono and converting the sample rate to 44100 Hz.
#
# Usage:
#   python fcwavlooper.py input.wav start_sample end_sample output.wav

# Example:
#   python fcwavlooper.py myfile.wav 0 44100 myfile_looped.wav

# By default it will create a loop that starts at the first sample and ends at the last sample (beginning to end).

from __future__ import annotations

import argparse
import struct
import sys
import wave
from pathlib import Path


TARGET_SAMPLE_RATE = 44100
TARGET_CHANNELS = 1
TARGET_BITS_PER_SAMPLE = 16


def _is_int(text: str) -> bool:
	try:
		int(text)
		return True
	except ValueError:
		return False


def parse_args(argv: list[str]) -> argparse.Namespace:
	parser = argparse.ArgumentParser(
		description=(
			"Convert a WAV file to Quake-friendly PCM (mono, 44100 Hz, 16-bit) "
			"and embed loop metadata (cue/LIST/smpl)."
		)
	)
	parser.add_argument("input_wav", help="Input WAV file")
	parser.add_argument("arg2", nargs="?", help="Optional start sample or output path")
	parser.add_argument("arg3", nargs="?", help="Optional end sample or output path")
	parser.add_argument("arg4", nargs="?", help="Optional output path")
	parser.add_argument("--start", type=int, help="Loop start sample (input timeline)")
	parser.add_argument("--end", type=int, help="Loop end sample (input timeline, inclusive)")
	parser.add_argument("-o", "--output", dest="output_wav", help="Output WAV path")

	args = parser.parse_args(argv)

	start_sample = args.start
	end_sample = args.end
	output_wav = args.output_wav

	extras = [value for value in (args.arg2, args.arg3, args.arg4) if value is not None]
	if len(extras) == 1:
		if _is_int(extras[0]):
			if start_sample is not None:
				parser.error("loop start provided both positionally and with --start")
			start_sample = int(extras[0])
		else:
			if output_wav is not None:
				parser.error("output provided both positionally and with --output")
			output_wav = extras[0]
	elif len(extras) == 2:
		if _is_int(extras[0]) and _is_int(extras[1]):
			if start_sample is not None:
				parser.error("loop start provided both positionally and with --start")
			if end_sample is not None:
				parser.error("loop end provided both positionally and with --end")
			start_sample = int(extras[0])
			end_sample = int(extras[1])
		elif _is_int(extras[0]) and not _is_int(extras[1]):
			if start_sample is not None:
				parser.error("loop start provided both positionally and with --start")
			if output_wav is not None:
				parser.error("output provided both positionally and with --output")
			start_sample = int(extras[0])
			output_wav = extras[1]
		else:
			parser.error(
				"could not parse positional arguments. Use: "
				"input [start_sample] [end_sample] [output.wav]"
			)
	elif len(extras) == 3:
		if not (_is_int(extras[0]) and _is_int(extras[1])):
			parser.error(
				"could not parse positional arguments. Use: "
				"input [start_sample] [end_sample] [output.wav]"
			)
		if start_sample is not None:
			parser.error("loop start provided both positionally and with --start")
		if end_sample is not None:
			parser.error("loop end provided both positionally and with --end")
		if output_wav is not None:
			parser.error("output provided both positionally and with --output")
		start_sample = int(extras[0])
		end_sample = int(extras[1])
		output_wav = extras[2]

	args.start_sample = 0 if start_sample is None else start_sample
	args.end_sample = end_sample
	args.output_wav = output_wav
	return args


def _read_sample(frame_data: bytes, offset: int, sample_width: int) -> int:
	if sample_width == 1:
		return frame_data[offset] - 128
	if sample_width == 2:
		return struct.unpack_from("<h", frame_data, offset)[0]
	if sample_width == 3:
		b0 = frame_data[offset]
		b1 = frame_data[offset + 1]
		b2 = frame_data[offset + 2]
		value = b0 | (b1 << 8) | (b2 << 16)
		if value & 0x800000:
			value -= 1 << 24
		return value
	if sample_width == 4:
		return struct.unpack_from("<i", frame_data, offset)[0]
	raise ValueError(f"Unsupported sample width: {sample_width}")


def pcm_to_mono_float(frame_data: bytes, channels: int, sample_width: int) -> list[float]:
	frame_size = channels * sample_width
	if frame_size <= 0:
		raise ValueError("Invalid WAV format: frame size is zero")
	if len(frame_data) % frame_size != 0:
		raise ValueError("Corrupt WAV data: frame data is not aligned to frame size")

	frame_count = len(frame_data) // frame_size
	max_abs = float(1 << (sample_width * 8 - 1))
	mono_samples = [0.0] * frame_count

	for frame_index in range(frame_count):
		base_offset = frame_index * frame_size
		mixed = 0
		for channel in range(channels):
			sample_offset = base_offset + channel * sample_width
			mixed += _read_sample(frame_data, sample_offset, sample_width)
		mono_samples[frame_index] = mixed / (channels * max_abs)

	return mono_samples


def resample_linear(samples: list[float], source_rate: int, target_rate: int) -> list[float]:
	if not samples:
		return []
	if source_rate == target_rate:
		return samples[:]

	target_count = max(1, int(round(len(samples) * target_rate / source_rate)))
	source_last_index = len(samples) - 1
	resampled = [0.0] * target_count

	for index in range(target_count):
		source_position = (index * source_rate) / float(target_rate)
		left = int(source_position)
		if left >= source_last_index:
			resampled[index] = samples[source_last_index]
			continue

		fraction = source_position - left
		left_value = samples[left]
		right_value = samples[left + 1]
		resampled[index] = left_value + (right_value - left_value) * fraction

	return resampled


def mono_float_to_pcm16(samples: list[float]) -> bytes:
	output = bytearray()
	for sample in samples:
		clamped = max(-1.0, min(1.0, sample))
		if clamped >= 0.0:
			value = int(clamped * 32767.0 + 0.5)
		else:
			value = int(clamped * 32768.0 - 0.5)
		if value < -32768:
			value = -32768
		elif value > 32767:
			value = 32767
		output.extend(struct.pack("<h", value))
	return bytes(output)


def _riff_chunk(chunk_id: bytes, payload: bytes) -> bytes:
	if len(chunk_id) != 4:
		raise ValueError("Chunk IDs must be exactly 4 bytes")
	padded_payload = payload + (b"\x00" if len(payload) % 2 else b"")
	return chunk_id + struct.pack("<I", len(payload)) + padded_payload


def build_cue_chunk(loop_start: int) -> bytes:
	payload = struct.pack("<I", 1)
	payload += struct.pack("<II4sIII", 0, 0, b"data", 0, 0, loop_start)
	return _riff_chunk(b"cue ", payload)


def build_list_chunk(loop_length: int) -> bytes:
	# Classic Quake's WAV parser reads loop length from LIST+24 and checks
	# for the literal "mark" at LIST+28.
	payload = (
		b"adtl"
		+ b"labl"
		+ struct.pack("<I", 12)
		+ struct.pack("<I", 0)
		+ struct.pack("<I", loop_length)
		+ b"mark"
		+ b"\x00\x00\x00\x00"
	)
	return _riff_chunk(b"LIST", payload)


def build_smpl_chunk(sample_rate: int, loop_start: int, loop_end: int) -> bytes:
	sample_period_ns = int(round(1_000_000_000 / sample_rate))
	payload = struct.pack(
		"<9I",
		0,
		0,
		sample_period_ns,
		60,
		0,
		0,
		0,
		1,
		0,
	)
	payload += struct.pack("<6I", 0, 0, loop_start, loop_end, 0, 0)
	return _riff_chunk(b"smpl", payload)


def write_quake_wav(output_path: Path, pcm_data: bytes, sample_rate: int, loop_start: int, loop_end: int) -> None:
	if loop_start < 0 or loop_end < loop_start:
		raise ValueError("Invalid loop range")

	fmt_payload = struct.pack(
		"<HHIIHH",
		1,
		TARGET_CHANNELS,
		sample_rate,
		sample_rate * TARGET_CHANNELS * (TARGET_BITS_PER_SAMPLE // 8),
		TARGET_CHANNELS * (TARGET_BITS_PER_SAMPLE // 8),
		TARGET_BITS_PER_SAMPLE,
	)

	loop_length = loop_end - loop_start + 1
	chunks = [
		_riff_chunk(b"fmt ", fmt_payload),
		build_cue_chunk(loop_start),
		build_list_chunk(loop_length),
		build_smpl_chunk(sample_rate, loop_start, loop_end),
		_riff_chunk(b"data", pcm_data),
	]

	riff_size = 4 + sum(len(chunk) for chunk in chunks)
	with output_path.open("wb") as handle:
		handle.write(b"RIFF")
		handle.write(struct.pack("<I", riff_size))
		handle.write(b"WAVE")
		for chunk in chunks:
			handle.write(chunk)


def process_wav(input_path: Path, output_path: Path, start_sample: int, end_sample: int | None) -> dict[str, int]:
	with wave.open(str(input_path), "rb") as wav_file:
		if wav_file.getcomptype() != "NONE":
			raise ValueError("Only uncompressed PCM WAV files are supported")

		channels = wav_file.getnchannels()
		sample_width = wav_file.getsampwidth()
		source_rate = wav_file.getframerate()
		frame_count = wav_file.getnframes()
		frame_data = wav_file.readframes(frame_count)

	if channels < 1:
		raise ValueError("Input WAV has no channels")
	if sample_width not in (1, 2, 3, 4):
		raise ValueError(f"Unsupported input bit depth: {sample_width * 8}")
	if frame_count <= 0:
		raise ValueError("Input WAV has no audio samples")
	if start_sample < 0:
		raise ValueError("start_sample must be >= 0")

	input_end_sample = frame_count - 1 if end_sample is None else end_sample
	if input_end_sample < 0:
		raise ValueError("end_sample must be >= 0")
	if input_end_sample < start_sample:
		raise ValueError("end_sample must be >= start_sample")
	if start_sample >= frame_count:
		raise ValueError(
			f"start_sample {start_sample} is beyond input range (max {frame_count - 1})"
		)

	# Clamp to available input data before conversion.
	input_end_sample = min(input_end_sample, frame_count - 1)

	mono_float = pcm_to_mono_float(frame_data, channels, sample_width)
	resampled = resample_linear(mono_float, source_rate, TARGET_SAMPLE_RATE)
	if not resampled:
		raise ValueError("Resampling produced no data")

	mapped_start = int(round(start_sample * TARGET_SAMPLE_RATE / source_rate))
	mapped_end = int(round(input_end_sample * TARGET_SAMPLE_RATE / source_rate))
	mapped_start = max(0, min(mapped_start, len(resampled) - 1))
	mapped_end = max(mapped_start, min(mapped_end, len(resampled) - 1))

	# Trim at the loop end so engines that ignore LIST/smpl still stop at the
	# desired loop endpoint.
	trimmed = resampled[: mapped_end + 1]
	pcm16_data = mono_float_to_pcm16(trimmed)

	loop_start = max(0, min(mapped_start, len(trimmed) - 1))
	loop_end = len(trimmed) - 1
	write_quake_wav(output_path, pcm16_data, TARGET_SAMPLE_RATE, loop_start, loop_end)

	return {
		"input_channels": channels,
		"input_bits": sample_width * 8,
		"input_rate": source_rate,
		"input_frames": frame_count,
		"output_rate": TARGET_SAMPLE_RATE,
		"output_frames": len(trimmed),
		"loop_start": loop_start,
		"loop_end": loop_end,
	}


def main(argv: list[str]) -> int:
	args = parse_args(argv)

	input_path = Path(args.input_wav)
	if not input_path.exists():
		print(f"Error: input file not found: {input_path}", file=sys.stderr)
		return 1

	if args.output_wav:
		output_path = Path(args.output_wav)
	else:
		output_path = input_path.with_name(f"{input_path.stem}_looped.wav")

	try:
		info = process_wav(input_path, output_path, args.start_sample, args.end_sample)
	except Exception as exc:
		print(f"Error: {exc}", file=sys.stderr)
		return 1

	print(f"Wrote: {output_path}")
	print(
		"Input: "
		f"{info['input_channels']}ch "
		f"{info['input_bits']}-bit "
		f"{info['input_rate']}Hz "
		f"({info['input_frames']} samples)"
	)
	print(
		"Output: "
		f"1ch {TARGET_BITS_PER_SAMPLE}-bit {info['output_rate']}Hz "
		f"({info['output_frames']} samples)"
	)
	print(f"Loop points: start={info['loop_start']} end={info['loop_end']}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main(sys.argv[1:]))


