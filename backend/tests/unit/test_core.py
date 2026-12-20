from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from app.core.clock import IST, FixedClock, require_aware, to_epoch_ms, to_ist
from app.core.crypto import SecretCipher
from app.core.secrets import SecretScrubber, mask, mask_mapping


def test_mask() -> None:
    assert mask("abcdefghijkl1234") == "****1234"
    assert mask("short") == "****"
    assert mask("") == ""


def test_mask_mapping_nested() -> None:
    out = mask_mapping(
        {
            "Authorization": "tokentoken1234",
            "mpin": "135790",
            "nested": [{"access_token": "abcdefghi9999"}],
            "qty": 75,
        }
    )
    assert out == {
        "Authorization": "****1234",
        "mpin": "****",
        "nested": [{"access_token": "****9999"}],
        "qty": 75,
    }


def test_scrubber() -> None:
    s = SecretScrubber(["supersecretvalue"])
    assert s.scrub("x supersecretvalue y") == "x ****alue y"


def test_logs_never_contain_registered_secret(capsys: pytest.CaptureFixture[str]) -> None:
    from app.core.logging import configure_logging, get_logger, register_secret

    configure_logging("INFO")
    register_secret("my-very-secret-token-777")
    get_logger("t").info("evt", detail="header my-very-secret-token-777", token="abc123456789")
    err = capsys.readouterr().err
    assert "my-very-secret-token" not in err
    assert "abc123456789" not in err
    rec = json.loads(err.strip().splitlines()[-1])
    assert rec["token"] == "****6789"


def test_clock_rejects_naive() -> None:
    with pytest.raises(ValueError):
        require_aware(datetime(2026, 1, 1))  # noqa: DTZ001
    with pytest.raises(ValueError):
        FixedClock(datetime(2026, 1, 1))  # noqa: DTZ001


def test_ist_conversion() -> None:
    dt = datetime(2026, 12, 21, 1, 35, tzinfo=UTC)
    assert to_ist(dt).hour == 7 and to_ist(dt).tzinfo == IST
    assert to_epoch_ms(dt) == int(dt.timestamp()) * 1000


def test_cipher_roundtrip() -> None:
    from cryptography.fernet import Fernet

    c = SecretCipher(Fernet.generate_key().decode())
    enc = c.encrypt("token-value")
    assert "token-value" not in enc
    assert c.decrypt(enc) == "token-value"
    with pytest.raises(ValueError):
        SecretCipher(Fernet.generate_key().decode()).decrypt(enc)
