"""Volcengine Doubao ASR 2.0, one utterance per WebSocket connection."""

import asyncio
import gzip
import json
import struct
import uuid
from contextlib import asynccontextmanager

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .sources import resample
from .stt import MissingSTTKey
from .utterance import clean_transcript, heard_speech

ENDPOINT = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
STREAM_ENDPOINT = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"
RESOURCE = "volc.seedasr.sauc.duration"
RATE = 16_000
PACKET_BYTES = RATE * 2 // 5  # 200 ms, mono PCM16
LANGUAGES = {
    "zh": "zh-CN",
    "en": "en-US",
    "ja": "ja-JP",
    "es": "es-MX",
    "pt": "pt-BR",
    "de": "de-DE",
    "fr": "fr-FR",
    "ko": "ko-KR",
    "ar": "ar-SA",
    "ru": "ru-RU",
    "it": "it-IT",
    "nl": "nl-NL",
    "tr": "tr-TR",
    "pl": "pl-PL",
    "uk": "uk-UA",
    "id": "id-ID",
    "fil": "fil-PH",
    "ms": "ms-MY",
    "th": "th-TH",
    "bn": "bn-BD",
    "el": "el-GR",
    "vi": "vi-VN",
    "ro": "ro-RO",
    "ne": "ne-NP",
    "yue": "yue-CN",
}


def _frame(payload: bytes, *, config: bool = False, final: bool = False) -> bytes:
    # Version 1, one header word, no sequence number. Only the config is JSON.
    kind = 0x10 if config else 0x20
    flags = 0x02 if final else 0
    encoding = 0x11 if config else 0x01  # gzip
    data = gzip.compress(payload, compresslevel=1)
    return struct.pack(">BBBBI", 0x11, kind | flags, encoding, 0, len(data)) + data


def _response(frame: bytes | str) -> tuple[bool, str]:
    if not isinstance(frame, bytes) or len(frame) < 8 or frame[0] != 0x11:
        raise RuntimeError("Invalid Volcengine ASR header")
    kind, flags = frame[1] >> 4, frame[1] & 15
    if kind == 0xF:
        # The server's message may contain request data. Report only its numeric code.
        raise RuntimeError(f"Volcengine ASR error {int.from_bytes(frame[4:8], 'big')}")
    offset = 8 if flags & 1 else 4  # optional signed sequence number
    if kind != 9 or flags > 3 or len(frame) < offset + 4:
        raise RuntimeError("Unexpected Volcengine ASR response")
    data = frame[offset + 4 :]
    if len(data) != int.from_bytes(frame[offset : offset + 4], "big") or frame[2] not in (0x10, 0x11):
        raise RuntimeError("Invalid Volcengine ASR payload")
    payload = json.loads(gzip.decompress(data) if frame[2] == 0x11 else data)
    text = payload.get("result", {}).get("text", "")
    if not isinstance(text, str):
        raise RuntimeError("Invalid Volcengine ASR transcript")
    return bool(flags & 2), text.strip()


class VolcengineTranscription:
    name = "volcengine:asr"

    def __init__(self, api_key: str | None, language: str = ""):
        self._key = api_key
        self.language = language

    @property
    def key_missing(self) -> bool:
        return not self._key

    @asynccontextmanager
    async def connection(self, endpoint: str):
        if self.key_missing:
            raise MissingSTTKey(self.name)
        audio = {"format": "pcm", "codec": "raw", "rate": RATE, "bits": 16, "channel": 1}
        # Only the single-utterance endpoint accepts a language hint.
        if self.language and endpoint == ENDPOINT:
            if self.language not in LANGUAGES:
                raise ValueError("Unsupported Volcengine language. Select automatic detection.")
            audio["language"] = LANGUAGES[self.language]
        config = {
            "user": {"uid": "freefall"},
            "audio": audio,
            "request": {"model_name": "bigmodel", "enable_itn": True, "enable_punc": True, "result_type": "full"},
        }
        headers = {
            "X-Api-Key": self._key,
            "X-Api-Resource-Id": RESOURCE,
            "X-Api-Request-Id": str(uuid.uuid4()),
        }
        try:
            async with connect(
                endpoint, additional_headers=headers, compression=None, open_timeout=8, close_timeout=2
            ) as ws:
                await ws.send(_frame(json.dumps(config).encode(), config=True))
                _response(await asyncio.wait_for(ws.recv(), 8))
                yield ws
        except InvalidStatus as exc:
            raise RuntimeError(f"Volcengine ASR HTTP {exc.response.status_code}") from None
        except WebSocketException:
            raise RuntimeError("Volcengine ASR connection failed") from None

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if self.key_missing:
            raise MissingSTTKey(self.name)
        if not pcm:
            return ""
        samples = resample(pcm, rate, RATE)
        if not samples:
            return ""
        async with asyncio.timeout(30), self.connection(ENDPOINT) as ws:
            for start in range(0, len(samples), PACKET_BYTES):
                end = start + PACKET_BYTES
                await ws.send(_frame(samples[start:end], final=end >= len(samples)))
            while True:
                final, text = _response(await ws.recv())
                if final:
                    return text


class VolcengineStream:
    """One push-to-talk recording. Only take() can return text to the planner."""

    # Freefall sends 24 kHz mono PCM16. Keep complete 160 ms packets aligned
    # across mic callbacks, including when the app changes its chunk size.
    packet_bytes = 24_000 * 2 * 160 // 1000

    def __init__(self, stt: VolcengineTranscription, emit):
        self.stt = stt
        self.emit = emit
        self._packets: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._task: asyncio.Task[str] | None = None
        self._offset = 0
        self._tail = b""
        self._released = False
        self._sent_end = False

    def feed(self, chunk: bytes, audio: bytearray) -> None:
        # No socket for a silent recording. Include a short lead-in so the
        # first syllable survives the silence check. Session caps the recording.
        if self._task is None:
            if not heard_speech(chunk, 24_000):
                return
            self._offset = max(0, len(audio) - len(chunk) - self.packet_bytes)
            self._task = asyncio.create_task(self._run())
        if self._task.done():
            return
        while len(audio) - self._offset >= self.packet_bytes:
            end = self._offset + self.packet_bytes
            self._packets.put_nowait(bytes(audio[self._offset : end]))
            self._offset = end
        self._tail = bytes(audio[self._offset :])

    async def _send(self, ws):
        while (packet := await self._packets.get()) is not None:
            await ws.send(_frame(resample(packet, 24_000, RATE)))
        self._sent_end = True
        await ws.send(_frame(resample(self._tail, 24_000, RATE), final=True))

    async def _receive(self, ws):
        previous = ""
        while True:
            final, text = _response(await ws.recv())
            if final:
                if not self._sent_end:
                    raise RuntimeError("Volcengine ASR ended before release")
                return text
            partial = clean_transcript(text)
            if partial and partial != previous and not self._released:
                await self.emit("live.transcript", role="user", text=partial[-400:], final=False)
                previous = partial

    async def _run(self) -> str:
        async with self.stt.connection(STREAM_ENDPOINT) as ws:
            sender = asyncio.create_task(self._send(ws))
            receiver = asyncio.create_task(self._receive(ws))
            try:
                _, text = await asyncio.gather(sender, receiver)
                return text
            finally:
                sender.cancel()
                receiver.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)

    async def take(self) -> str:
        if self._task is None:
            return ""
        self._released = True
        self._packets.put_nowait(None)
        text = clean_transcript(await asyncio.wait_for(self._task, 15))
        if text:
            await self.emit("live.transcript", role="user", text=text[-400:], final=True)
        return text

    def cancel(self) -> None:
        if self._task is not None:
            if not self._task.done():
                self._task.cancel()
            elif not self._task.cancelled():
                self._task.exception()
