import asyncio
import json
import os
import warnings

import certifi

os.environ.setdefault("SSL_CERT_FILE", certifi.where())
os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())

warnings.filterwarnings("ignore", category=DeprecationWarning, message="'audioop' is deprecated.*")

try:
    import audioop
except ImportError:
    try:
        import audioop_lts as audioop  # type: ignore[no-redef]
    except ImportError as error:
        raise RuntimeError(
            "audioop is unavailable in this Python environment. Install 'audioop-lts' for Python 3.13+."
        ) from error

from array import array
from dataclasses import dataclass, field
import logging
import math
from queue import Empty, Full, Queue
import ctypes.util
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import aiohttp
import discord
from discord.opus import Decoder, OpusError
from discord.ext import commands, voice_recv

try:
    import davey  # type: ignore[reportMissingImports]
except ImportError:
    davey = None

try:
    import speech_recognition as sr  # type: ignore[reportMissingImports]
except ImportError:
    sr = None

try:
    import vosk  # type: ignore[reportMissingImports]
except ImportError:
    vosk = None

def _find_ffmpeg() -> str:
    """Return the path to the FFmpeg binary, preferring a project-local copy."""
    local = Path(__file__).parent / "ffmpeg"
    if local.is_file():
        return str(local.resolve())
    return "ffmpeg"


FFMPEG_PATH = _find_ffmpeg()


from config import (
    BOT_PREFIX,
    DEFAULT_SPEED_WOBBLE_AMOUNT,
    DEFAULT_TRACK_VOLUME,
    DISCORD_TOKEN,
    MUSIC_DIR,
    SPEECH_RECOGNIZER,
    SPEED_WOBBLE_MAX_CHANGE_SECONDS,
    SPEED_WOBBLE_MAX_TARGET_SPEED,
    SPEED_WOBBLE_MIN_CHANGE_SECONDS,
    SPEED_WOBBLE_MIN_TARGET_SPEED,
    SPEED_WOBBLE_RENDER_SAMPLE_RATE,
    TEMP_AUDIO_DIR,
    TRACK_SPEED_WOBBLE_AMOUNT,
    TRACKS,
    TRACK_VOLUME,
    VOICE_COMMAND_MAX_SECONDS,
    VOICE_COMMAND_MIN_SECONDS,
    VOICE_COMMAND_PRE_ROLL_SECONDS,
    VOICE_COMMAND_SILENCE_SECONDS,
    VOICE_KEYWORD_ALIASES,
    VOICE_KEYWORD_COOLDOWN_SECONDS,
    VOICE_MIN_RMS,
    VOICE_RECOGNITION_QUEUE_SIZE,
    VOICE_RECOGNITION_WORKERS,
    VOSK_MODEL_DIR,
    VOSK_SAMPLE_RATE,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("discord.voice_state").setLevel(logging.DEBUG)
logging.getLogger("discord.ext.voice_recv.gateway").setLevel(logging.WARNING)
logging.getLogger("discord.ext.voice_recv.reader").setLevel(logging.WARNING)

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix=BOT_PREFIX, intents=intents, case_insensitive=True)


@dataclass
class ListeningSession:
    target_user_id: int
    text_channel_id: int
    started_at: float = field(default_factory=time.monotonic)
    packet_count: int = 0
    last_packet_at: float | None = None
    recognition_count: int = 0
    speech_burst_count: int = 0
    skipped_recognition_count: int = 0
    queued_recognition_count: int = 0
    dropped_recognition_count: int = 0
    completed_recognition_count: int = 0
    keyword_event_count: int = 0
    last_audio_rms: int | None = None
    last_transcript: str | None = None
    last_error: str | None = None
    last_keyword_at: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class SpeechJob:
    sequence: int
    user_id: int
    user_name: str
    pcm: bytes
    created_at: float


@dataclass(frozen=True)
class SpeechResult:
    sequence: int
    user_id: int
    user_name: str
    text: str | None
    candidates: tuple[str, ...]
    keyword: str | None
    error: str | None
    created_at: float
    completed_at: float


@dataclass(frozen=True)
class PlaybackRender:
    source_path: Path
    temporary_path: Path | None
    volume: float
    wobble_amount: float
    wobble_change_seconds: float | None


listening_sessions: dict[int, ListeningSession] = {}
vosk_model = None
vosk_model_error: str | None = None
vosk_model_lock = threading.Lock()


class TargetSpeechSink(voice_recv.AudioSink):
    sample_rate = 48_000
    sample_width = 2
    channels = 2

    def __init__(self, guild_id: int, target_user_id: int):
        super().__init__()
        self.guild_id = guild_id
        self.target_user_id = target_user_id
        self.decoder = None
        self.pre_speech_buffer = bytearray()
        self.utterance_buffer = bytearray()
        self.speech_active = False
        self.speech_started_at = 0.0
        self.silence_seconds = 0.0
        self.job_sequence = 0
        self.next_result_sequence = 0
        self.completed_results: dict[int, SpeechResult] = {}
        self.job_queue: Queue[SpeechJob | None] = Queue(maxsize=VOICE_RECOGNITION_QUEUE_SIZE)
        self.result_queue: asyncio.Queue[SpeechResult] = asyncio.Queue()
        self.stop_event = threading.Event()
        self.worker_threads: list[threading.Thread] = []
        self.result_dispatcher_task = bot.loop.create_task(self.dispatch_results())
        self._cleaned_up = False
        self._opus_available = ctypes.util.find_library("opus") is not None
        if not self._opus_available:
            project_lib = Path(__file__).parent / "lib"
            local_opus = project_lib / "libopus.dylib"
            if local_opus.exists():
                try:
                    discord.opus.load_opus(str(local_opus))
                    self._opus_available = True
                    logging.info("Loaded Opus library from project lib/ directory.")
                except Exception as error:
                    logging.warning("Failed to load Opus from project lib/: %s", error)
        if not self._opus_available:
            logging.warning("Opus native library not found; voice decoding is unavailable.")
        else:
            try:
                self.decoder = Decoder()
            except Exception as error:  # pragma: no cover - environment specific
                self._opus_available = False
                logging.warning("Failed to load Opus decoder: %s", error)
        self.start_workers()

    def wants_opus(self) -> bool:
        return True

    def write(self, user, data) -> None:
        if user is None or user.id != self.target_user_id:
            return

        session = listening_sessions.get(self.guild_id)

        if session is not None:
            session.packet_count += 1
            session.last_packet_at = time.monotonic()

        opus_data = data.opus

        if not opus_data or not isinstance(opus_data, (bytes, bytearray)):
            return

        opus_data = self.decrypt_dave_audio(user.id, opus_data)

        if opus_data is None:
            return

        if not self._opus_available or self.decoder is None:
            if session is not None:
                session.last_error = "Voice decoding unavailable: native Opus library not found."
            logging.warning("Skipping voice packet because Opus decoding is unavailable.")
            return

        try:
            data.pcm = self.decoder.decode(opus_data, fec=False)
            data.packet.decrypted_data = opus_data
        except OpusError as error:
            if session is not None:
                session.last_error = f"OpusError: {error}"

            logging.debug("Opus decode failed for user %s: %s", user.id, error)
            return

        self.queue_recognition(user, data.pcm)

    def queue_recognition(self, user, pcm: bytes) -> None:
        if SPEECH_RECOGNIZER != "vosk" and sr is None:
            session = listening_sessions.get(self.guild_id)

            if session is not None:
                session.last_error = "SpeechRecognition is not installed."

            return

        bytes_per_second = self.sample_rate * self.sample_width * self.channels
        pre_roll_bytes = int(bytes_per_second * VOICE_COMMAND_PRE_ROLL_SECONDS)
        packet_seconds = len(pcm) / bytes_per_second

        mono_pcm = audioop.tomono(pcm, self.sample_width, 1, 1)
        rms = audioop.rms(mono_pcm, self.sample_width)
        is_voice = rms >= VOICE_MIN_RMS

        session = listening_sessions.get(self.guild_id)

        if session is not None:
            session.last_audio_rms = rms

        self.pre_speech_buffer.extend(pcm)

        if len(self.pre_speech_buffer) > pre_roll_bytes:
            del self.pre_speech_buffer[:-pre_roll_bytes]

        if is_voice:
            if not self.speech_active:
                self.speech_active = True
                self.speech_started_at = time.monotonic()
                self.silence_seconds = 0.0
                self.utterance_buffer = bytearray(self.pre_speech_buffer)

                if session is not None:
                    session.speech_burst_count += 1

            self.utterance_buffer.extend(pcm)
            self.silence_seconds = 0.0
        elif self.speech_active:
            self.utterance_buffer.extend(pcm)
            self.silence_seconds += packet_seconds

        if not self.speech_active:
            return

        utterance_seconds = len(self.utterance_buffer) / bytes_per_second
        should_flush = (
            self.silence_seconds >= VOICE_COMMAND_SILENCE_SECONDS
            or utterance_seconds >= VOICE_COMMAND_MAX_SECONDS
        )

        if not should_flush:
            return

        clip = bytes(self.utterance_buffer)
        self.reset_utterance()

        if utterance_seconds < VOICE_COMMAND_MIN_SECONDS:
            return

        self.submit_clip(user, clip)

    def reset_utterance(self) -> None:
        self.speech_active = False
        self.speech_started_at = 0.0
        self.silence_seconds = 0.0
        self.utterance_buffer.clear()

    def submit_clip(self, user, clip: bytes) -> None:
        session = listening_sessions.get(self.guild_id)
        job = SpeechJob(
            sequence=self.job_sequence,
            user_id=user.id,
            user_name=str(user),
            pcm=clip,
            created_at=time.monotonic(),
        )
        self.job_sequence += 1

        try:
            self.job_queue.put_nowait(job)
        except Full:
            try:
                self.job_queue.get_nowait()
                self.job_queue.task_done()
            except Empty:
                pass

            if session is not None:
                session.dropped_recognition_count += 1

            try:
                self.job_queue.put_nowait(job)
            except Full:
                if session is not None:
                    session.dropped_recognition_count += 1
                    session.last_error = "Speech recognition queue is full."
                return

        if session is not None:
            session.queued_recognition_count += 1

    def start_workers(self) -> None:
        worker_count = max(1, VOICE_RECOGNITION_WORKERS)

        for index in range(worker_count):
            worker = threading.Thread(
                target=self.speech_worker,
                args=(index,),
                daemon=True,
                name=f"speech-worker-{self.guild_id}-{index}",
            )
            worker.start()
            self.worker_threads.append(worker)

    def speech_worker(self, worker_index: int) -> None:
        recognizer = sr.Recognizer() if sr is not None else None

        while not self.stop_event.is_set():
            try:
                job = self.job_queue.get(timeout=0.2)
            except Empty:
                continue

            try:
                if job is None:
                    return

                result = self.recognize_job(recognizer, job)

                if not self._cleaned_up:
                    bot.loop.call_soon_threadsafe(self.receive_speech_result, result)
            finally:
                self.job_queue.task_done()

    def recognize_job(self, recognizer, job: SpeechJob) -> SpeechResult:
        mono_pcm = audioop.tomono(job.pcm, self.sample_width, 1, 1)
        rms = audioop.rms(mono_pcm, self.sample_width)

        if rms < VOICE_MIN_RMS:
            return SpeechResult(
                sequence=job.sequence,
                user_id=job.user_id,
                user_name=job.user_name,
                text=None,
                candidates=(),
                keyword=None,
                error=f"Audio too quiet for speech recognition (rms={rms}).",
                created_at=job.created_at,
                completed_at=time.monotonic(),
            )

        candidates, error = process_speech(recognizer, mono_pcm, self.sample_rate, self.sample_width)
        text = candidates[0] if candidates else None
        keyword = find_voice_keyword(candidates)

        return SpeechResult(
            sequence=job.sequence,
            user_id=job.user_id,
            user_name=job.user_name,
            text=text,
            candidates=candidates,
            keyword=keyword,
            error=error,
            created_at=job.created_at,
            completed_at=time.monotonic(),
        )

    def receive_speech_result(self, result: SpeechResult) -> None:
        if self._cleaned_up:
            return

        self.completed_results[result.sequence] = result

        while self.next_result_sequence in self.completed_results:
            completed_result = self.completed_results.pop(self.next_result_sequence)
            self.next_result_sequence += 1
            self.result_queue.put_nowait(completed_result)

    async def dispatch_results(self) -> None:
        while True:
            result = await self.result_queue.get()

            try:
                await self.dispatch_result(result)
            finally:
                self.result_queue.task_done()

    async def dispatch_result(self, result: SpeechResult) -> None:
        session = listening_sessions.get(self.guild_id)

        if session is None or session.target_user_id != result.user_id:
            return

        session.completed_recognition_count += 1
        session.recognition_count += 1

        if result.error is not None:
            session.last_error = result.error

        if result.text:
            session.last_transcript = result.text
            latency = result.completed_at - result.created_at
            logging.info("%s said: %s (recognized in %.2fs)", result.user_name, result.text, latency)

            if len(result.candidates) > 1:
                logging.info("Speech alternatives: %s", " | ".join(result.candidates[:5]))

        if result.keyword is not None:
            session.keyword_event_count += 1
            await handle_voice_transcript(self.guild_id, result.user_id, result.text or "", keyword=result.keyword)
        elif result.text:
            await handle_voice_transcript(self.guild_id, result.user_id, result.text)

    def _try_enable_passthrough(self) -> bool:
        """Enable DAVE passthrough mode if supported, so unencrypted Opus data passes through."""
        voice_client = self.voice_client
        connection = getattr(voice_client, "_connection", None)
        dave_session = getattr(connection, "dave_session", None)
        if dave_session is None:
            return False
        try:
            if getattr(dave_session, "can_passthrough", False):
                dave_session.set_passthrough_mode(True)
                logging.info("Enabled DAVE passthrough mode for unencrypted audio.")
                return True
        except Exception as exc:
            logging.debug("Could not enable DAVE passthrough mode: %s", exc)
        return False

    def decrypt_dave_audio(self, user_id: int, opus_data: bytes) -> bytes | None:
        """Decrypt DAVE-encrypted audio. Returns decrypted Opus bytes, or
        None if the packet should be skipped entirely."""
        if davey is None:
            return opus_data

        voice_client = self.voice_client
        connection = getattr(voice_client, "_connection", None)
        dave_session = getattr(connection, "dave_session", None)
        dave_protocol_version = getattr(connection, "dave_protocol_version", 0)

        if dave_session is None or dave_protocol_version == 0:
            return opus_data

        try:
            decrypted = dave_session.decrypt(user_id, davey.MediaType.audio, opus_data)
            if decrypted is not None and decrypted is not opus_data and len(decrypted) > 0:
                logging.debug("DAVE decrypt succeeded for user %s (%d bytes -> %d bytes)", user_id, len(opus_data), len(decrypted))
            return decrypted
        except Exception as error:
            error_msg = str(error)

            if "UnencryptedWhenPassthroughDisabled" in error_msg:
                if self._try_enable_passthrough():
                    try:
                        return dave_session.decrypt(user_id, davey.MediaType.audio, opus_data)
                    except Exception:
                        pass
                    return opus_data

                logging.info(
                    "Unencrypted packet for user %s — passthrough not available, using raw data.",
                    user_id,
                )
                return opus_data

            if "NoDecryptorForUser" in error_msg:
                return None

            session = listening_sessions.get(self.guild_id)
            if session is not None:
                session.last_error = f"DAVE decrypt error: {error.__class__.__name__}: {error}"

            return None

    def cleanup(self) -> None:
        if self._cleaned_up:
            return

        self._cleaned_up = True
        self.stop_event.set()

        for _ in self.worker_threads:
            try:
                self.job_queue.put_nowait(None)
            except Full:
                break

        if not self.result_dispatcher_task.done():
            bot.loop.call_soon_threadsafe(self.result_dispatcher_task.cancel)


def has_module(module_name: str) -> bool:
    try:
        __import__(module_name)
    except ImportError:
        return False

    return True


def get_voice_client(ctx: commands.Context) -> discord.VoiceClient | None:
    if ctx.guild is None:
        return None

    return ctx.guild.voice_client


def get_track_path(keyword: str) -> Path:
    return MUSIC_DIR / TRACKS[keyword]


def get_track_volume(keyword: str) -> float:
    raw_volume = TRACK_VOLUME.get(keyword, DEFAULT_TRACK_VOLUME)

    try:
        volume = float(raw_volume)
    except (TypeError, ValueError):
        logging.warning(
            "Invalid volume for %s: %r. Using default %.2f.",
            keyword,
            raw_volume,
            DEFAULT_TRACK_VOLUME,
        )
        return DEFAULT_TRACK_VOLUME

    return max(0.0, min(volume, 3.0))


def get_speed_wobble_amount(keyword: str) -> float:
    raw_amount = TRACK_SPEED_WOBBLE_AMOUNT.get(keyword, DEFAULT_SPEED_WOBBLE_AMOUNT)

    try:
        amount = float(raw_amount)
    except (TypeError, ValueError):
        logging.warning(
            "Invalid speed wobble amount for %s: %r. Using default %.2f.",
            keyword,
            raw_amount,
            DEFAULT_SPEED_WOBBLE_AMOUNT,
        )
        return DEFAULT_SPEED_WOBBLE_AMOUNT

    return max(0.0, min(amount, 1.0))


def format_filter_number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


class PlaybackRenderError(RuntimeError):
    pass


def create_temp_audio_path(suffix: str) -> Path:
    TEMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    descriptor, path = tempfile.mkstemp(prefix="wobble_", suffix=suffix, dir=TEMP_AUDIO_DIR)
    os.close(descriptor)
    return Path(path)


def cleanup_temp_audio(path: Path | None) -> None:
    if path is None:
        return

    try:
        path.unlink(missing_ok=True)
    except OSError:
        logging.debug("Could not remove temporary audio file %s", path, exc_info=True)


def decode_track_to_samples(track_path: Path) -> tuple[array, int, int]:
    decoded_path = create_temp_audio_path(".wav")

    try:
        result = subprocess.run(
            [
                FFMPEG_PATH,
                "-y",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(track_path),
                "-vn",
                "-ac",
                "2",
                "-ar",
                str(SPEED_WOBBLE_RENDER_SAMPLE_RATE),
                "-sample_fmt",
                "s16",
                str(decoded_path),
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=20,
        )

        if result.returncode != 0:
            raise PlaybackRenderError(result.stderr.strip() or "FFmpeg could not decode the track.")

        with wave.open(str(decoded_path), "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            sample_rate = wav_file.getframerate()
            frames = wav_file.readframes(wav_file.getnframes())

        if channels != 2 or sample_width != 2:
            raise PlaybackRenderError("Decoded audio was not 16-bit stereo PCM.")

        samples = array("h")
        samples.frombytes(frames)

        if sys.byteorder != "little":
            samples.byteswap()

        return samples, sample_rate, channels
    except OSError as error:
        raise PlaybackRenderError(f"FFmpeg decode failed: {error}") from error
    finally:
        cleanup_temp_audio(decoded_path)


def clamp_pcm_sample(value: float) -> int:
    return max(-32768, min(32767, round(value)))


def random_wobble_speed(amount: float) -> float:
    min_target_speed = min(SPEED_WOBBLE_MIN_TARGET_SPEED, SPEED_WOBBLE_MAX_TARGET_SPEED)
    max_target_speed = max(SPEED_WOBBLE_MIN_TARGET_SPEED, SPEED_WOBBLE_MAX_TARGET_SPEED)
    full_range_speed = random.uniform(min_target_speed, max_target_speed)

    return max(0.25, min(3.0, 1.0 + ((full_range_speed - 1.0) * amount)))


def build_random_speed_points(max_seconds: float, amount: float) -> tuple[list[tuple[float, float]], float]:
    min_change_seconds = max(0.03, min(SPEED_WOBBLE_MIN_CHANGE_SECONDS, SPEED_WOBBLE_MAX_CHANGE_SECONDS))
    max_change_seconds = max(min_change_seconds, max(SPEED_WOBBLE_MIN_CHANGE_SECONDS, SPEED_WOBBLE_MAX_CHANGE_SECONDS))
    points = [(0.0, 1.0)]
    current_time = 0.0
    intervals = []

    while current_time < max_seconds:
        interval = random.uniform(min_change_seconds, max_change_seconds)
        current_time += interval
        intervals.append(interval)
        points.append((current_time, random_wobble_speed(amount)))

    average_change_seconds = sum(intervals) / len(intervals) if intervals else 0.0
    return points, average_change_seconds


def ease_speed(start_speed: float, end_speed: float, progress: float) -> float:
    eased = (1.0 - math.cos(max(0.0, min(progress, 1.0)) * math.pi)) / 2.0
    return start_speed + ((end_speed - start_speed) * eased)


def apply_varispeed_wobble(
    samples: array,
    sample_rate: int,
    channels: int,
    amount: float,
    volume: float,
) -> tuple[array, float]:
    frame_count = len(samples) // channels

    if frame_count < 2:
        return samples, 0.0

    output = array("h")
    input_position = 0.0
    output_frame = 0
    min_target_speed = min(SPEED_WOBBLE_MIN_TARGET_SPEED, SPEED_WOBBLE_MAX_TARGET_SPEED)
    max_output_frames = int((frame_count / max(0.25, min_target_speed)) * 1.2)
    max_output_seconds = max_output_frames / sample_rate
    speed_points, average_change_seconds = build_random_speed_points(max_output_seconds, amount)
    speed_point_index = 0

    while input_position < frame_count - 1 and output_frame < max_output_frames:
        output_time = output_frame / sample_rate

        while speed_point_index < len(speed_points) - 2 and output_time > speed_points[speed_point_index + 1][0]:
            speed_point_index += 1

        start_time, start_speed = speed_points[speed_point_index]
        end_time, end_speed = speed_points[min(speed_point_index + 1, len(speed_points) - 1)]
        progress = 1.0 if end_time == start_time else (output_time - start_time) / (end_time - start_time)
        speed = ease_speed(start_speed, end_speed, progress)
        base_frame = int(input_position)
        fraction = input_position - base_frame
        base_index = base_frame * channels
        next_index = base_index + channels

        for channel in range(channels):
            current_sample = samples[base_index + channel]
            next_sample = samples[next_index + channel]
            interpolated = current_sample + ((next_sample - current_sample) * fraction)
            output.append(clamp_pcm_sample(interpolated * volume))

        input_position += speed
        output_frame += 1

    return output, average_change_seconds


def write_samples_to_wav(path: Path, samples: array, sample_rate: int, channels: int) -> None:
    output_samples = array("h", samples)

    if sys.byteorder != "little":
        output_samples.byteswap()

    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(output_samples.tobytes())


def render_track_for_playback(track_path: Path, keyword: str) -> PlaybackRender:
    amount = get_speed_wobble_amount(keyword)
    volume = get_track_volume(keyword)

    if amount == 0.0:
        return PlaybackRender(track_path, None, volume, amount, None)

    rendered_path = create_temp_audio_path(".wav")

    try:
        samples, sample_rate, channels = decode_track_to_samples(track_path)
        rendered_samples, average_change_seconds = apply_varispeed_wobble(
            samples,
            sample_rate,
            channels,
            amount,
            volume,
        )
        write_samples_to_wav(rendered_path, rendered_samples, sample_rate, channels)
    except Exception:
        cleanup_temp_audio(rendered_path)
        raise

    return PlaybackRender(rendered_path, rendered_path, volume, amount, average_change_seconds)


def get_voice_keyword_terms() -> dict[str, set[str]]:
    terms = {keyword: {keyword.lower()} for keyword in TRACKS}
    terms["stop"] = {"stop"}

    for keyword, aliases in VOICE_KEYWORD_ALIASES.items():
        normalized_keyword = keyword.lower()

        if normalized_keyword not in terms:
            terms[normalized_keyword] = {normalized_keyword}

        terms[normalized_keyword].update(alias.lower() for alias in aliases)

    return terms


def find_keyword(text: str) -> str | None:
    lowered = text.lower()

    for keyword in TRACKS:
        pattern = rf"\b{re.escape(keyword.lower())}\b"
        if re.search(pattern, lowered):
            return keyword

    if re.search(r"\bstop\b", lowered):
        return "stop"

    return None


def find_voice_keyword(candidates: tuple[str, ...]) -> str | None:
    """Check only the primary transcript for keyword matches.
    Skips short junk words (1-4 letters) unless the keyword itself is short."""
    if not candidates:
        return None

    primary = candidates[0].lower().strip()
    terms_by_keyword = get_voice_keyword_terms()

    # Skip very short utterances that are likely false positives
    words = primary.split()
    if len(words) == 1 and len(words[0]) <= 4:
        # Only allow if the single word IS a keyword or term
        for keyword, terms in terms_by_keyword.items():
            for term in terms:
                if words[0] == term:
                    if keyword == "stop" or keyword in TRACKS:
                        return keyword
        return None

    for keyword, terms in terms_by_keyword.items():
        for term in terms:
            pattern = rf"(^|\s){re.escape(term)}($|\s)"
            if re.search(pattern, primary):
                if keyword == "stop" or keyword in TRACKS:
                    return keyword

    return None


def get_vosk_model():
    global vosk_model, vosk_model_error

    if vosk_model is not None:
        return vosk_model

    with vosk_model_lock:
        if vosk_model is not None:
            return vosk_model

        if vosk is None:
            vosk_model_error = "Vosk is not installed. Run: python -m pip install -r requirements.txt"
            return None

        if not VOSK_MODEL_DIR.exists():
            vosk_model_error = f"Vosk model folder is missing: {VOSK_MODEL_DIR}"
            return None

        try:
            vosk.SetLogLevel(-1)
            vosk_model = vosk.Model(str(VOSK_MODEL_DIR))
            vosk_model_error = None
        except Exception as error:
            vosk_model_error = f"{error.__class__.__name__}: {error}"
            return None

    return vosk_model


def get_vosk_grammar() -> str:
    terms: set[str] = set()

    for keyword_terms in get_voice_keyword_terms().values():
        terms.update(keyword_terms)

    return json.dumps(sorted(terms) + ["[unk]"])


def extract_vosk_transcripts(response: dict) -> tuple[str, ...]:
    transcripts: list[str] = []

    for alternative in response.get("alternatives", []):
        text = alternative.get("text", "")

        if text and text not in transcripts:
            transcripts.append(text)

    text = response.get("text", "")

    if text and text not in transcripts:
        transcripts.append(text)

    return tuple(transcripts)


def recognize_with_vosk(mono_pcm: bytes, sample_rate: int, sample_width: int) -> tuple[tuple[str, ...], str | None]:
    model = get_vosk_model()

    if model is None:
        return (), vosk_model_error or "Vosk model is not available."

    try:
        audio = audioop.ratecv(
            mono_pcm,
            sample_width,
            1,
            sample_rate,
            VOSK_SAMPLE_RATE,
            None,
        )[0]
        recognizer = vosk.KaldiRecognizer(model, VOSK_SAMPLE_RATE)

        if hasattr(recognizer, "SetMaxAlternatives"):
            recognizer.SetMaxAlternatives(5)

        recognizer.AcceptWaveform(audio)
        response = json.loads(recognizer.FinalResult())
        candidates = extract_vosk_transcripts(response)

        if not candidates:
            return (), "Speech was heard, but no local keyword was recognized."

        return candidates, None
    except Exception as error:
        return (), f"Vosk error: {error.__class__.__name__}: {error}"


def get_internal_voice_state(voice_client: discord.VoiceClient | None) -> str:
    if voice_client is None:
        return "none"

    connection = getattr(voice_client, "_connection", None)
    state = getattr(connection, "state", None)

    if state is None:
        return "unknown"

    return getattr(state, "name", str(state))


def get_voice_mode(voice_client: discord.VoiceClient | None) -> str:
    if voice_client is None:
        return "none"

    try:
        return str(voice_client.mode)
    except Exception:
        return "unknown"


def get_dave_status(voice_client: discord.VoiceClient | None) -> str:
    if voice_client is None:
        return "none"

    connection = getattr(voice_client, "_connection", None)
    dave_session = getattr(connection, "dave_session", None)
    dave_version = getattr(connection, "dave_protocol_version", 0)
    dave_ready = getattr(dave_session, "ready", False) if dave_session is not None else False

    return f"v{dave_version}, ready={dave_ready}"


async def cleanup_voice_client(ctx: commands.Context) -> None:
    voice_client = get_voice_client(ctx)

    if voice_client is None:
        return

    try:
        await voice_client.disconnect(force=True)
    except Exception:
        logging.debug("Ignoring voice cleanup error", exc_info=True)


def needs_receive_client(voice_client: discord.VoiceClient | None) -> bool:
    return voice_client is None or not isinstance(voice_client, voice_recv.VoiceRecvClient)


async def wait_until_connected(
    voice_client: discord.VoiceClient,
    timeout: float = 5.0,
) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout

    while asyncio.get_running_loop().time() < deadline:
        if voice_client.is_connected():
            return True

        await asyncio.sleep(0.25)

    return voice_client.is_connected()


async def connect_to_author_voice(
    ctx: commands.Context,
    *,
    self_deaf: bool = False,
    force_reconnect: bool = False,
) -> discord.VoiceClient | None:
    voice_state = getattr(ctx.author, "voice", None)

    if voice_state is None or voice_state.channel is None:
        await ctx.send("Join a voice channel first.")
        return None

    existing_client = get_voice_client(ctx)

    if existing_client is not None and existing_client.is_connected() and not force_reconnect:
        if needs_receive_client(existing_client):
            await existing_client.disconnect(force=True)
        else:
            if existing_client.channel != voice_state.channel:
                await existing_client.move_to(voice_state.channel)

            return existing_client

    existing_client = get_voice_client(ctx)

    if existing_client is not None and existing_client.is_connected() and not force_reconnect:
        if existing_client.channel != voice_state.channel:
            await existing_client.move_to(voice_state.channel)

        return existing_client

    await cleanup_voice_client(ctx)

    try:
        voice_client = await voice_state.channel.connect(
            cls=voice_recv.VoiceRecvClient,
            timeout=20.0,
            reconnect=False,
            self_deaf=self_deaf,
        )
    except asyncio.TimeoutError:
        await cleanup_voice_client(ctx)
        await ctx.send("Voice connection timed out before Discord marked me as connected.")
        return None
    except aiohttp.WSServerHandshakeError as error:
        await cleanup_voice_client(ctx)
        await ctx.send(f"Voice websocket failed: status `{error.status}`, message `{error.message}`.")
        return None
    except aiohttp.ClientError as error:
        await cleanup_voice_client(ctx)
        await ctx.send(f"Voice websocket/network error: `{error}`.")
        return None
    except discord.ConnectionClosed as error:
        await cleanup_voice_client(ctx)
        await ctx.send(f"Discord closed the voice websocket with code `{error.code}`.")
        return None
    except discord.ClientException as error:
        await cleanup_voice_client(ctx)
        await ctx.send(f"Could not connect to voice: `{error}`.")
        return None

    if await wait_until_connected(voice_client):
        return voice_client

    state = get_internal_voice_state(voice_client)
    await cleanup_voice_client(ctx)
    await ctx.send(f"I joined visually, but Discord never completed voice connection. State was `{state}`.")
    return None


def can_trigger_keyword(session: ListeningSession, keyword: str) -> bool:
    now = time.monotonic()
    last_triggered = session.last_keyword_at.get(keyword, 0)

    if now - last_triggered < VOICE_KEYWORD_COOLDOWN_SECONDS:
        return False

    session.last_keyword_at[keyword] = now
    return True


def stop_playback_only(voice_client: discord.VoiceClient) -> None:
    if hasattr(voice_client, "stop_playing"):
        voice_client.stop_playing()
        return

    voice_client.stop()


async def start_track(
    voice_client: discord.VoiceClient,
    text_channel: discord.abc.Messageable,
    keyword: str,
    *,
    announce: bool = True,
) -> None:
    track_path = get_track_path(keyword)

    if not track_path.exists():
        await text_channel.send(f"I know `{keyword}`, but the file is missing: `{track_path}`")
        return

    try:
        playback = await asyncio.to_thread(render_track_for_playback, track_path, keyword)
    except PlaybackRenderError as error:
        await text_channel.send(f"I could not prepare the wobble audio: `{error}`.")
        return

    if voice_client.is_playing() or voice_client.is_paused():
        stop_playback_only(voice_client)

    try:
        ffmpeg_kwargs = {"before_options": "-nostdin"}

        if playback.temporary_path is None and playback.volume != 1.0:
            ffmpeg_kwargs["options"] = f"-filter:a volume={format_filter_number(playback.volume)}"

        audio_source = discord.FFmpegOpusAudio(str(playback.source_path), executable=FFMPEG_PATH, **ffmpeg_kwargs)
        voice_client.play(
            audio_source,
            after=lambda error: log_playback_finished(error, keyword, playback.temporary_path),
        )
    except discord.ClientException as error:
        cleanup_temp_audio(playback.temporary_path)
        await text_channel.send(f"I could not start playback: `{error}`.")
        return
    except discord.DiscordException as error:
        cleanup_temp_audio(playback.temporary_path)
        await text_channel.send(f"Discord had a playback problem: `{error}`.")
        return

    if announce:
        if playback.wobble_change_seconds is None:
            await text_channel.send(
                f"Playing `{keyword}` at volume `{playback.volume:g}`, wobble intensity `{playback.wobble_amount:g}`."
            )
        else:
            await text_channel.send(
                f"Playing `{keyword}` at volume `{playback.volume:g}`, "
                f"random wobble intensity `{playback.wobble_amount:g}` changing about every "
                f"`{playback.wobble_change_seconds:.2f}` seconds."
            )


def log_playback_finished(error: Exception | None, keyword: str, temporary_path: Path | None = None) -> None:
    cleanup_temp_audio(temporary_path)

    if error:
        logging.error("Playback failed for %s: %s", keyword, error)
        return

    logging.info("Finished playing %s", keyword)


async def handle_voice_transcript(guild_id: int, user_id: int, text: str, keyword: str | None = None) -> None:
    session = listening_sessions.get(guild_id)

    if session is None or session.target_user_id != user_id:
        return

    guild = bot.get_guild(guild_id)
    text_channel = bot.get_channel(session.text_channel_id)

    if guild is None or text_channel is None:
        return

    voice_client = guild.voice_client

    if voice_client is None or not voice_client.is_connected():
        return

    # ── Track keyword handling ──────────────────────────────────────────
    if keyword is not None:
        if keyword == "stop":
            if voice_client.is_playing() or voice_client.is_paused():
                stop_playback_only(voice_client)
            return

        if keyword in TRACKS and can_trigger_keyword(session, keyword):
            if voice_client.is_playing() or voice_client.is_paused():
                stop_playback_only(voice_client)
            await start_track(voice_client, text_channel, keyword, announce=False)
            return


def extract_google_transcripts(response) -> tuple[str, ...]:
    if not response:
        return ()

    if isinstance(response, str):
        return (response,)

    alternatives = response.get("alternative", []) if isinstance(response, dict) else []
    transcripts: list[str] = []

    for alternative in alternatives:
        transcript = alternative.get("transcript") if isinstance(alternative, dict) else None

        if transcript and transcript not in transcripts:
            transcripts.append(transcript)

    return tuple(transcripts)


def process_speech(recognizer, mono_pcm: bytes, sample_rate: int, sample_width: int) -> tuple[tuple[str, ...], str | None]:
    try:
        if SPEECH_RECOGNIZER == "vosk":
            return recognize_with_vosk(mono_pcm, sample_rate, sample_width)

        if sr is None:
            return (), "SpeechRecognition is not installed."

        audio = sr.AudioData(mono_pcm, sample_rate, sample_width)

        if SPEECH_RECOGNIZER == "sphinx":
            keyword_entries = [(keyword, 1.0) for keyword in TRACKS] + [("stop", 1.0)]
            return (recognizer.recognize_sphinx(audio, keyword_entries=keyword_entries),), None

        if SPEECH_RECOGNIZER == "google":
            response = recognizer.recognize_google(audio, language="en-US", show_all=True)
            candidates = extract_google_transcripts(response)

            if not candidates:
                raise sr.UnknownValueError()

            return candidates, None

        recognizer_method = getattr(recognizer, f"recognize_{SPEECH_RECOGNIZER}")
        return (recognizer_method(audio),), None
    except Exception as error:
        if sr is not None and isinstance(error, sr.UnknownValueError):
            message = "Speech was heard, but no words were recognized."
        else:
            message = f"{error.__class__.__name__}: {error}"

        logging.info("Speech recognition skipped a chunk: %s", message)
        return (), message


def process_transcript(guild_id: int):
    def callback(user, text: str) -> None:
        if user is None or not text:
            return

        session = listening_sessions.get(guild_id)

        if session is not None and session.target_user_id == user.id:
            session.last_transcript = text

        logging.info("%s said: %s", user, text)
        asyncio.run_coroutine_threadsafe(
            handle_voice_transcript(guild_id, user.id, text),
            bot.loop,
        )

    return callback


def on_listening_stopped(guild_id: int):
    def callback(error: Exception | None) -> None:
        session = listening_sessions.get(guild_id)

        if error is not None:
            message = f"{error.__class__.__name__}: {error}"
            logging.error("Voice listening stopped: %s", message)

            if session is not None:
                session.last_error = message
        else:
            logging.info("Voice listening stopped")

    return callback


@bot.event
async def on_ready() -> None:
    logging.info("Logged in as %s", bot.user)


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
    if isinstance(error, commands.CommandNotFound):
        return

    logging.exception("Command failed", exc_info=error)
    await ctx.send("That command failed. Check the terminal for the exact voice connection error.")


@bot.command(name="join", aliases=["j"])
async def join(ctx: commands.Context) -> None:
    voice_client = await connect_to_author_voice(ctx, self_deaf=False, force_reconnect=True)

    if voice_client is not None:
        await ctx.send(f"Connected to `{voice_client.channel}`.")


@bot.command(name="leave", aliases=["dc", "disconnect"])
async def leave(ctx: commands.Context) -> None:
    voice_client = get_voice_client(ctx)

    if voice_client is None:
        await ctx.send("I do not have an active voice client.")
        return

    await voice_client.disconnect(force=True)
    await ctx.send("Disconnected from voice.")


@bot.command(name="debugvoice", aliases=["vdebug"])
async def debug_voice(ctx: commands.Context) -> None:
    voice_client = get_voice_client(ctx)
    author_voice = getattr(ctx.author, "voice", None)
    author_channel = author_voice.channel if author_voice and author_voice.channel else None

    if voice_client is None:
        await ctx.send(f"Voice debug: no bot voice client. Your channel: `{author_channel}`.")
        return

    await ctx.send(
        "Voice debug: "
        f"channel=`{voice_client.channel}`, "
        f"is_connected=`{voice_client.is_connected()}`, "
        f"state=`{get_internal_voice_state(voice_client)}`, "
        f"mode=`{get_voice_mode(voice_client)}`, "
        f"dave=`{get_dave_status(voice_client)}`, "
        f"latency=`{voice_client.latency}`."
    )


@bot.command(name="voicehelp", aliases=["vh", "vhelp"])
async def voice_help(ctx: commands.Context) -> None:
    await ctx.send(
        "Music bot commands:\n"
        "`!join` / `!j` - join your voice channel.\n"
        "`!leave` / `!dc` - leave voice.\n"
        "`!play <keyword>` / `!p <keyword>` - play a configured track.\n"
        "`!stop` / `!s` - stop the current track.\n"
        "`!wobble <keyword> <0-1>` / `!wb <keyword> <0-1>` - change speed wobble intensity.\n"
        "`!listen` / `!l` - listen only to you for voice keywords.\n"
        "`!listenstop` / `!ls` - stop voice keyword listening.\n"
        "`!listening` / `!listenstatus` - show voice listening status.\n"
        "`!tracks` / `!tl` - show tracks, missing files, volume, and speed wobble."
    )


@bot.command(name="tracks", aliases=["tracklist", "tl"])
async def tracks(ctx: commands.Context) -> None:
    lines = []

    for keyword in sorted(TRACKS):
        track_path = get_track_path(keyword)
        status = "ok" if track_path.exists() else "missing"
        volume = get_track_volume(keyword)
        wobble_amount = get_speed_wobble_amount(keyword)
        lines.append(f"`{keyword}` -> `{TRACKS[keyword]}` ({status}, volume {volume:g}, wobble intensity {wobble_amount:g})")

    message = "Tracks:\n" + "\n".join(lines)

    if len(message) > 1900:
        message = message[:1850] + "\n...too many tracks to show in one message."

    await ctx.send(message)


@bot.command(name="wobble", aliases=["wb"])
async def wobble(ctx: commands.Context, keyword: str | None = None, amount: str | None = None) -> None:
    if keyword is None:
        await ctx.send("Choose a track keyword, for example `!wobble run 1`, `!wobble run 0.5`, or `!wobble run off`.")
        return

    keyword = keyword.lower()

    if keyword not in TRACKS:
        available = ", ".join(sorted(TRACKS))
        await ctx.send(f"I do not know `{keyword}`. Available tracks: {available}")
        return

    if amount is None:
        wobble_amount = get_speed_wobble_amount(keyword)
        await ctx.send(f"`{keyword}` speed wobble intensity is `{wobble_amount:g}`.")
        return

    if amount.lower() in {"off", "reset", "normal", "none"}:
        wobble_amount = 0.0
    else:
        try:
            wobble_amount = float(amount)
        except ValueError:
            await ctx.send("Wobble must be a number from `0` to `1`, or `off`.")
            return

    wobble_amount = max(0.0, min(wobble_amount, 1.0))
    TRACK_SPEED_WOBBLE_AMOUNT[keyword] = wobble_amount

    await ctx.send(
        f"`{keyword}` speed wobble intensity is now `{wobble_amount:g}`. "
        "This live setting lasts until the bot restarts; edit `config.py` to make it permanent."
    )


@bot.command(name="play", aliases=["p"])
async def play(ctx: commands.Context, keyword: str | None = None) -> None:
    if keyword is None:
        await ctx.send("Choose a track keyword, for example `!play run`.")
        return

    keyword = keyword.lower()

    if keyword not in TRACKS:
        available = ", ".join(sorted(TRACKS))
        await ctx.send(f"I do not know `{keyword}`. Available tracks: {available}")
        return

    track_path = get_track_path(keyword)

    if not track_path.exists():
        await ctx.send(f"I know `{keyword}`, but the file is missing: `{track_path}`")
        return

    voice_client = await connect_to_author_voice(ctx, self_deaf=False)

    if voice_client is None:
        return

    await start_track(voice_client, ctx.channel, keyword)


@bot.command(name="stop", aliases=["s"])
async def stop(ctx: commands.Context) -> None:
    voice_client = get_voice_client(ctx)

    if voice_client is None or not voice_client.is_connected():
        await ctx.send("I am not connected to voice.")
        return

    if not voice_client.is_playing() and not voice_client.is_paused():
        await ctx.send("Nothing is playing right now.")
        return

    stop_playback_only(voice_client)
    await ctx.send("Stopped playback.")


@bot.command(name="listen", aliases=["l"])
async def listen(ctx: commands.Context) -> None:
    if ctx.guild is None:
        await ctx.send("Voice listening only works in a server.")
        return

    voice_client = await connect_to_author_voice(ctx, self_deaf=False)

    if voice_client is None:
        return

    if not isinstance(voice_client, voice_recv.VoiceRecvClient):
        await ctx.send("This voice connection cannot receive audio. Restart the bot and try `!listen` again.")
        return

    if voice_client.is_listening():
        voice_client.stop_listening()

    listening_sessions[ctx.guild.id] = ListeningSession(
        target_user_id=ctx.author.id,
        text_channel_id=ctx.channel.id,
    )

    filtered_sink = TargetSpeechSink(ctx.guild.id, ctx.author.id)

    try:
        voice_client.listen(
            filtered_sink,
            after=on_listening_stopped(ctx.guild.id),
        )
    except discord.ClientException as error:
        listening_sessions.pop(ctx.guild.id, None)
        await ctx.send(f"I could not start listening: `{error}`.")
        return

    await ctx.send(
        f"Listening only to {ctx.author.mention} for: "
        f"{', '.join(sorted(TRACKS))}, stop. No audio is saved."
    )


@bot.command(name="listenstop", aliases=["ls"])
async def listen_stop(ctx: commands.Context) -> None:
    if ctx.guild is None:
        return

    listening_sessions.pop(ctx.guild.id, None)
    voice_client = get_voice_client(ctx)

    if isinstance(voice_client, voice_recv.VoiceRecvClient) and voice_client.is_listening():
        voice_client.stop_listening()
        await ctx.send("Stopped voice keyword listening.")
        return

    await ctx.send("I was not listening for voice keywords.")


@bot.command(name="listening", aliases=["listenstatus"])
async def listening(ctx: commands.Context) -> None:
    if ctx.guild is None:
        return

    session = listening_sessions.get(ctx.guild.id)
    voice_client = get_voice_client(ctx)
    is_listening = isinstance(voice_client, voice_recv.VoiceRecvClient) and voice_client.is_listening()

    if session is None:
        await ctx.send(f"Voice keyword listening is off. receive_active=`{is_listening}`.")
        return

    target = ctx.guild.get_member(session.target_user_id)
    target_label = target.mention if target is not None else "not found"
    seconds_since_packet = (
        None if session.last_packet_at is None else round(time.monotonic() - session.last_packet_at, 1)
    )

    await ctx.send(
        f"Voice keyword listening target={target_label}, target_id=`{session.target_user_id}`, "
        f"receive_active=`{is_listening}`, mode=`{get_voice_mode(voice_client)}`, "
        f"dave=`{get_dave_status(voice_client)}`, "
        f"packets=`{session.packet_count}`, speech_bursts=`{session.speech_burst_count}`, "
        f"queued_jobs=`{session.queued_recognition_count}`, completed_jobs=`{session.completed_recognition_count}`, "
        f"dropped_jobs=`{session.dropped_recognition_count}`, keyword_events=`{session.keyword_event_count}`, "
        f"last_rms=`{session.last_audio_rms}`, seconds_since_packet=`{seconds_since_packet}`, "
        f"last_transcript=`{session.last_transcript}`, last_error=`{session.last_error}`."
    )


# ── Commands ─────────────────────────────────────────────────────────────────


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise RuntimeError("DISCORD_TOKEN is missing. Add it to your .env file.")

    logging.info("Python %s at %s", sys.version.split()[0], sys.executable)
    logging.info("discord.py %s", discord.__version__)
    logging.info("davey installed: %s", has_module("davey"))
    logging.info("speech recognizer: %s", SPEECH_RECOGNIZER)

    if SPEECH_RECOGNIZER == "vosk":
        logging.info("vosk installed: %s", has_module("vosk"))
        logging.info("vosk model path: %s", VOSK_MODEL_DIR)

    if sys.version_info < (3, 10):
        raise RuntimeError("This bot requires Python 3.10 or newer.")

    if sys.version_info >= (3, 14):
        raise RuntimeError("This bot is not tested on Python 3.14+. Please use Python 3.10-3.13.")

    bot.run(DISCORD_TOKEN, log_handler=None)
