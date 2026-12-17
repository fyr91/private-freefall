"""Volcengine Doubao ASR 2.0, one utterance per WebSocket connection."""

import asyncio
import gzip
import json
import struct
import uuid

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .sources import resample
from .stt import MissingSTTKey

ENDPOINT = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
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

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if self.key_missing:
            raise MissingSTTKey(self.name)
        if not pcm:
            return ""
        samples = resample(pcm, rate, RATE)
        if not samples:
            return ""
        audio = {"format": "pcm", "codec": "raw", "rate": RATE, "bits": 16, "channel": 1}
        if self.language:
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
            async with (
                asyncio.timeout(30),
                connect(ENDPOINT, additional_headers=headers, compression=None, open_timeout=8, close_timeout=2) as ws,
            ):
                await ws.send(_frame(json.dumps(config).encode(), config=True))
                _response(await ws.recv())  # validate the handshake before uploading audio
                for start in range(0, len(samples), PACKET_BYTES):
                    end = start + PACKET_BYTES
                    await ws.send(_frame(samples[start:end], final=end >= len(samples)))
                while True:
                    final, text = _response(await ws.recv())
                    if final:
                        return text
        except InvalidStatus as exc:
            raise RuntimeError(f"Volcengine ASR HTTP {exc.response.status_code}") from None
        except WebSocketException:
            raise RuntimeError("Volcengine ASR connection failed") from None
