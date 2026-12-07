import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from custom_components.aux_home import api as api_module
from custom_components.aux_home import climate as climate_module

HOST = "https://eu-smthome-api.aux-global.com"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=1024)
PUBKEY = base64.b64encode(
    _KEY.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
).decode()


def control_hex(power=True, mode=4, temp=22.0, wire_fan=5, swing=False):
    b = [0] * 23
    b[0], b[1] = 0xBB, 0x00
    whole = int(temp)
    b[10] = (whole - 8) << 3
    b[12] = 0x80 if temp != whole else 0
    b[11] = 0x40 if swing else 0x20
    b[13] = wire_fan << 5
    b[15] = mode << 5
    b[18] = (1 << 5) if power else 0
    return bytes(b).hex()


def running_hex(room=20):
    b = [0] * 23
    b[0], b[1] = 0xBB, 0x00
    b[15] = room + 32
    return bytes(b).hex()


def device(device_id="dev-1", alias="Kitchen", **kwargs):
    room = kwargs.pop("room", 20)
    return {
        "deviceId": device_id,
        "alias": alias,
        "mac": "aa:bb",
        "modelId": "AUX-24K",
        "online": True,
        "status": {"control": control_hex(**kwargs), "running": running_hex(room), "type": "uart"},
    }


def mock_login(aioclient_mock, code=200, token="tok-1", uid="uid-1"):
    aioclient_mock.get(f"{HOST}/app/auth/getPubkey", json={"code": 200, "data": PUBKEY})
    if code == 200:
        body = {"code": 200, "data": {"token": {"token": token}, "appUser": {"uid": uid, "nickName": "Jamie"}}}
    else:
        body = {"code": code, "message": "Incorrect account or password"}
    aioclient_mock.post(f"{HOST}/app/auth/login/pwd", json=body)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def no_refresh_delay(monkeypatch):
    monkeypatch.setattr(climate_module, "REFRESH_DELAY", 0)
    monkeypatch.setattr(api_module, "MIN_CONTROL_INTERVAL", 0)
