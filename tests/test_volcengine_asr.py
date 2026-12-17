import asyncio
import gzip
import json
import struct

import pytest

from freefall.audio import volcengine
from freefall.audio.stt import MissingSTTKey, make_stt, missing_key
from freefall.cli import serve_notes, voice_check
from freefall.config import Config


def response(text, final=False):
    body = gzip.compress(json.dumps({"result": {"text": text}}).encode())
    return struct.pack(">BBBBiI", 0x11, 0x93 if final else 0x91, 0x11, 0, -2 if final else 1, len(body)) + body


def test_volcengine_push_to_talk(monkeypatch):
    sent = []
    replies = iter([response(""), response("你"), response("你好。", final=True)])

    class Socket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, data):
            sent.append(data)

        async def recv(self):
            return next(replies)

    def connect(url, additional_headers, **kwargs):
        assert url == "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
        assert additional_headers["X-Api-Key"] == "test-only"
        assert additional_headers["X-Api-Resource-Id"] == "volc.seedasr.sauc.duration"
        return Socket()

    monkeypatch.setattr(volcengine, "connect", connect)
    monkeypatch.setenv("VOLCENGINE_SPEECH_API_KEY", "test-only")
    cfg = Config(stt="volcengine:asr", stt_language="zh")
    stt = make_stt(cfg.stt, cfg)
    assert asyncio.run(stt.transcribe(bytes(19_200), 24_000)) == "你好。"
    assert [f[1] for f in sent] == [0x10, 0x20, 0x22]
    config = json.loads(gzip.decompress(sent[0][8:]))
    assert config["audio"]["language"] == "zh-CN"
    assert config["audio"]["rate"] == 16000
    assert [len(gzip.decompress(f[8:])) for f in sent[1:]] == [6400, 6400]


def test_missing_volcengine_key_never_reroutes_audio_to_planner(monkeypatch):
    monkeypatch.delenv("VOLCENGINE_SPEECH_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    cfg = Config(provider="deepseek:deepseek-flash", stt="volcengine:asr")
    serve_notes(cfg)
    assert cfg.stt == "volcengine:asr"
    assert "VOLCENGINE_SPEECH_API_KEY" in voice_check(cfg)[1]
    stt = make_stt(cfg.stt, cfg)
    assert missing_key(stt)
    with pytest.raises(MissingSTTKey):
        asyncio.run(stt.transcribe(bytes(9600), 24000))


def test_volcengine_rejects_truncated_responses_and_redacts_errors():
    with pytest.raises(RuntimeError, match="Invalid"):
        volcengine._response(response("partial")[:-1])
    with pytest.raises(RuntimeError, match="error 401$"):
        volcengine._response(struct.pack(">BBBBI", 0x11, 0xF0, 0x10, 0, 401) + b"private error details")
