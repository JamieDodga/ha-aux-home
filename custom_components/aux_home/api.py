"""Client for AUX's own cloud, the one the AUX Home app uses.

The protocol was reverse engineered by Gijs Zwegers for his Homey app
(https://github.com/GijsZwegers/com.zwegersit.auxairco, MIT licence).
This is a Python port of his client so Home Assistant can use it.

How a login works:
1. Ask the server for a fresh RSA public key (GET /app/auth/getPubkey).
2. Encrypt the password with that key, and the email with a fixed AES key
   that ships inside the AUX Home app.
3. POST both to /app/auth/login/pwd and get a bearer token back.
After that every request just carries the token.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import re
import time
from typing import Any

import aiohttp
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_LOGGER = logging.getLogger(__name__)

AUX_HOST = "https://eu-smthome-api.aux-global.com"
USER_AGENT = "AUXAC/2.3.2 (iPhone; iOS 18.6.2; Scale/3.00)"

# Identifies the app itself before you are logged in. Not a secret.
STATIC_APP_TOKEN = (
    "MDczZTVlYzk2NTJjNGM2N2JjOWE1ZmI0YWU2NGRhMzZAZGUyMTRjNDZmOGY2NGZjMmEzNjQ1ODM5YmI1OTQyZjU="
)

# Fixed AES-128-ECB key the AUX Home app uses to scramble the email address.
ACCOUNT_AES_KEY = b"4083aux63e3444a2"

LOGIN_PATH = "/app/auth/login/pwd"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)

# Values the control API expects ("intent" values).
MODE_AUTO = 0
MODE_COOL = 1
MODE_DRY = 2
MODE_HEAT = 4
MODE_FAN = 6

FAN_LOW = 0
FAN_MEDIUM = 1
FAN_HIGH = 2
FAN_MUTE = 3
FAN_AUTO = 4
FAN_TURBO = 5
FAN_MEDIUM_LOW = 6
FAN_MEDIUM_HIGH = 7

# Swing ("up_down_swing" / "left_right_swing"): 0 means swinging, 7 means
# off, anything else is a fixed louvre position. Horizontal positions 4 and 5
# are swapped on the wire (4 -> 6), and 4 also means swinging.
VERTICAL_SWING_VALUES = {"on": 0, "position_1": 1, "position_2": 2, "position_3": 3,
                         "position_4": 4, "position_5": 5, "off": 7}
HORIZONTAL_SWING_VALUES = {"on": 0, "position_1": 1, "position_2": 2, "position_3": 3,
                           "position_4": 6, "position_5": 5, "off": 7}
VERTICAL_SWING_NAMES = {value: name for name, value in VERTICAL_SWING_VALUES.items()}
HORIZONTAL_SWING_NAMES = {value: name for name, value in HORIZONTAL_SWING_VALUES.items()} | {4: "on"}

# Display ("screen"): 0 off, 1 on, 2 automatic (light sensor)
DISPLAY_VALUES = {"off": 0, "on": 1, "auto": 2}
DISPLAY_NAMES = {value: name for name, value in DISPLAY_VALUES.items()}

# AUX's own app waits at least this long between two commands to one unit.
# Commands sent closer together can be silently dropped.
MIN_CONTROL_INTERVAL = 3.0

ENERGY_PATH = "/app/bl/statistics/status"

# Codes AUX uses (in the reply body, not HTTP) when a token stops working,
# typically because the same account just signed in somewhere else.
SESSION_EXPIRED_CODES = {401, 60008, 60106}

# The status the server reports uses older "wire" numbers for fan speed.
# medium-low, medium-high and silent have no wire value, so they can be set
# but not read back.
WIRE_FAN_TO_INTENT = {
    1: FAN_HIGH,
    2: FAN_MEDIUM,
    3: FAN_LOW,
    4: FAN_TURBO,
    5: FAN_AUTO,
}


class AuxError(Exception):
    """Something went wrong talking to the AUX cloud."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        http_status: int | None = None,
        path: str | None = None,
        api_message: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.path = path
        self.api_message = api_message


class AuxConnectionError(AuxError):
    """Could not reach the AUX cloud (network problem or timeout)."""


class AuxAuthError(AuxError):
    """The login was refused. reason is invalid_auth, locked or lock_warning."""

    def __init__(self, message: str, reason: str, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.reason = reason


class AuxSessionExpired(AuxError):
    """The saved token is no longer accepted, so we need to log in again."""


class AuxEnergyUnavailable(AuxError):
    """AUX didn't give electricity usage for this unit (or doesn't offer it)."""


def _login_failure_reason(err: AuxError) -> str | None:
    """Decide whether an error means the login itself was rejected."""
    if err.code == 9021 or err.http_status == 429:
        return "locked"
    if err.code == 9022:
        return "lock_warning"
    if err.code == 60009:
        return "invalid_auth"
    message = err.api_message or ""
    if re.search(r"account.*lock|too many.*(attempt|login)", message, re.I):
        return "locked"
    if re.search(r"incorrect|invalid|wrong", message, re.I) and re.search(
        r"password|account|credentials", message, re.I
    ):
        return "invalid_auth"
    if err.path == LOGIN_PATH:
        status = err.http_status or 200
        if status == 401:
            return "invalid_auth"
        if status == 403:
            return "invalid_auth"
        if err.code is not None and status < 500 and (err.code < 500 or err.code >= 1000):
            return "invalid_auth"
    return None


def _is_session_expired(err: AuxError) -> bool:
    if err.http_status == 401 or err.code in SESSION_EXPIRED_CODES:
        return True
    return bool(
        re.search(
            r"(?:token|session).*(?:expired|invalid|unauthori[sz]ed)"
            r"|(?:expired|invalid).*(?:token|session)"
            r"|not logged in|please (?:log|sign) in",
            err.api_message or "",
            re.I,
        )
    )


def encrypt_account(email: str) -> str:
    """Scramble the email the same way the AUX Home app does."""
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(email.encode()) + padder.finalize()
    encryptor = Cipher(algorithms.AES(ACCOUNT_AES_KEY), modes.ECB()).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode()


def encrypt_password(public_key_b64: str, password: str) -> str:
    """RSA-encrypt the password with the key the server just gave us."""
    key = serialization.load_der_public_key(base64.b64decode(public_key_b64))
    if not isinstance(key, RSAPublicKey):
        raise AuxError("AUX cloud sent a public key that is not RSA")
    data = password.encode()
    # A 1024-bit key can only encrypt 117 bytes at a time with PKCS#1 v1.5.
    chunk_size = key.key_size // 8 - 11
    chunks = [
        key.encrypt(data[offset : offset + chunk_size], asym_padding.PKCS1v15())
        for offset in range(0, max(len(data), 1), chunk_size)
    ]
    return base64.b64encode(b"".join(chunks)).decode()


def _hex_bytes(value: Any) -> list[int] | None:
    if not isinstance(value, str) or len(value) < 2:
        return None
    try:
        return list(bytes.fromhex(value[: len(value) // 2 * 2]))
    except ValueError:
        return None


def find_device_dicts(data: Any) -> list[dict[str, Any]]:
    """Collect every device in the reply, wherever it sits.

    Your own devices come back as a plain list. Shared devices may come back
    wrapped in another object (for example grouped by home), so look through
    nested lists and objects for anything with a deviceId, once each.
    """
    found: dict[str, dict[str, Any]] = {}

    def walk(node: Any, depth: int) -> None:
        if depth > 6:
            return
        if isinstance(node, dict):
            device_id = node.get("deviceId")
            if device_id:
                found.setdefault(str(device_id), node)
                return
            for value in node.values():
                walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node:
                walk(value, depth + 1)

    walk(data, 0)
    return list(found.values())


def describe_shape(data: Any, depth: int = 0) -> str:
    """Summarise a reply's structure without including any of its values."""
    if depth > 3:
        return "..."
    if isinstance(data, dict):
        inner = ", ".join(f"{key}: {describe_shape(value, depth + 1)}" for key, value in list(data.items())[:20])
        return "{" + inner + "}"
    if isinstance(data, list):
        if not data:
            return "[]"
        return f"[{len(data)} x {describe_shape(data[0], depth + 1)}]"
    return type(data).__name__


def _find_rows(node: Any, depth: int = 0) -> list[dict[str, Any]] | None:
    """Find the list of {"dtval": ..., "dval": ...} rows wherever it is."""
    if depth > 4:
        return None
    if isinstance(node, list):
        if any(isinstance(item, dict) and ("dtval" in item or "error" in item) for item in node):
            return [item for item in node if isinstance(item, dict)]
        for item in node:
            found = _find_rows(item, depth + 1)
            if found is not None:
                return found
    elif isinstance(node, dict):
        for value in node.values():
            found = _find_rows(value, depth + 1)
            if found is not None:
                return found
    return None


def parse_energy(payload: Any) -> dict[str, float]:
    """Turn AUX's usage reply into {"2026-12-07": kWh, ...}.

    AUX's Chinese app gets {"code": "200", "list": [{"dtval": "2026-10-07",
    "dval": "1"}, ...]}, one row per day, with numbers sent as text. Errors
    come back inside the list, like [{"error": "macaddr-error"}].
    """
    if not isinstance(payload, dict):
        raise AuxEnergyUnavailable(f"unexpected reply: {describe_shape(payload)}")
    code = _int(payload.get("code"))
    rows = _find_rows(payload)
    errors = [str(row["error"]) for row in rows or [] if row.get("error")]
    if errors:
        raise AuxEnergyUnavailable(f"AUX said: {', '.join(errors)} (code {payload.get('code')})", code=code)
    if code not in (None, 0, 200):
        message = payload.get("message") or payload.get("msg") or ""
        raise AuxEnergyUnavailable(f"code {payload.get('code')} {message}".strip(), code=code)
    if rows is None:
        if code in (0, 200):
            return {}  # Offered, but nothing recorded yet
        raise AuxEnergyUnavailable(f"unexpected reply: {describe_shape(payload)}")
    usage: dict[str, float] = {}
    for row in rows:
        day = row.get("dtval")
        try:
            kwh = float(row.get("dval"))
        except (TypeError, ValueError):
            continue
        if day:
            usage[str(day)] = kwh
    return usage


def energy_device_id(mac: str) -> str:
    """The usage endpoint wants the MAC address, no separators, lower case."""
    return re.sub(r"[^0-9a-fA-F]", "", mac).lower()


@dataclass
class AuxState:
    """What the air conditioner is set to, decoded from the status hex."""

    power: bool | None = None
    mode: int | None = None
    target_temperature: float | None = None
    fan_speed: int | None = None
    swing_active: bool | None = None
    current_temperature: float | None = None
    # Only known if AUX reports them as named fields; otherwise the
    # integration remembers what it last set.
    vertical_swing: int | None = None
    horizontal_swing: int | None = None
    sleep: bool | None = None
    eco: bool | None = None
    display: int | None = None


def _named_fields(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Some AUX servers report state as named fields instead of hex."""
    for candidate in (raw.get("data"), raw.get("status")):
        if isinstance(candidate, dict) and ("on_off" in candidate or "air_con_func" in candidate):
            return candidate
    return None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def apply_named_fields(state: AuxState, fields: dict[str, Any] | None) -> AuxState:
    """Fill in anything the hex status didn't give us from named fields."""
    if not fields:
        return state
    if state.power is None and _int(fields.get("on_off")) is not None:
        state.power = bool(_int(fields.get("on_off")))
    if state.mode is None:
        state.mode = _int(fields.get("air_con_func"))
    if state.target_temperature is None and _int(fields.get("temperature")) is not None:
        half = 0.5 if _int(fields.get("temperature_decimal")) or _int(fields.get("half")) else 0.0
        state.target_temperature = _int(fields.get("temperature")) + half
    state.vertical_swing = _int(fields.get("up_down_swing"))
    state.horizontal_swing = _int(fields.get("left_right_swing"))
    if _int(fields.get("sleep_mode")) is not None:
        state.sleep = bool(_int(fields.get("sleep_mode")))
    if _int(fields.get("eco")) is not None:
        state.eco = bool(_int(fields.get("eco")))
    if _int(fields.get("auto_screen")):
        state.display = 2
    elif _int(fields.get("screen_on_off")) is not None:
        state.display = _int(fields.get("screen_on_off"))
    return state


def parse_state(status: dict[str, Any] | None) -> AuxState:
    """Decode status.control and status.running.

    The layout matches the old local Broadlink AC protocol:
    control byte 10 = setpoint, 12 = half degree flag, 13 = fan,
    15 = mode, 18 = power. Room temperature is running byte 15 minus 32.
    """
    state = AuxState()
    if not isinstance(status, dict):
        return state

    control = _hex_bytes(status.get("control"))
    if control and len(control) > 18:
        half = 0.5 if control[12] & 0x80 else 0.0
        state.power = bool((control[18] >> 5) & 1)
        state.mode = control[15] >> 5
        state.target_temperature = (control[10] >> 3) + 8 + half
        state.fan_speed = WIRE_FAN_TO_INTENT.get(control[13] >> 5)
        state.swing_active = control[11] != 0x20

    running = _hex_bytes(status.get("running"))
    if running and len(running) > 15:
        temperature = running[15] - 32
        if -20 <= temperature <= 60:
            state.current_temperature = float(temperature)

    return state


@dataclass
class AuxDevice:
    """One air conditioner on the account."""

    device_id: str
    name: str
    mac: str
    model_id: str
    online: bool
    state: AuxState
    raw: dict[str, Any] = field(repr=False)

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> AuxDevice:
        online = raw.get("online", True)
        return cls(
            device_id=str(raw.get("deviceId")),
            name=str(raw.get("alias") or "AUX air conditioner"),
            mac=str(raw.get("mac") or ""),
            model_id=str(raw.get("modelId") or ""),
            online=bool(online) if not isinstance(online, str) else online not in ("0", "false"),
            state=apply_named_fields(parse_state(raw.get("status")), _named_fields(raw)),
            raw=raw,
        )


class AuxHomeClient:
    """Talks to the AUX Home cloud for one account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        country: str,
        token: str | None = None,
        on_token_change: Callable[[str], None] | None = None,
    ) -> None:
        self._session = session
        self._email = email.strip()
        self._password = password
        self._country = country
        self.token = token
        self.uid: str | None = None
        self.nickname: str | None = None
        self._on_token_change = on_token_change
        self._login_lock = asyncio.Lock()
        self._warned_empty = False
        self.min_control_interval = MIN_CONTROL_INTERVAL
        self._control_locks: dict[str, asyncio.Lock] = {}
        self._last_control: dict[str, float] = {}

    def _headers(self, bearer: str | None) -> dict[str, str]:
        return {
            "Accept": "*/*",
            "Accept-Language": "en-US",
            "aid": "1",
            "os": "2",
            "country": self._country,
            "User-Agent": USER_AGENT,
            "Authorization": f"bearer {bearer or STATIC_APP_TOKEN}",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        bearer: str | None = None,
        params: dict[str, str] | None = None,
        body: Any = None,
        raw: bool = False,
    ) -> Any:
        """Call the AUX cloud.

        With raw=True the whole reply comes back unchecked (apart from HTTP
        errors and "signed in elsewhere"), for endpoints that don't follow the
        usual {"code": 200, "data": ...} shape.
        """
        try:
            async with self._session.request(
                method,
                AUX_HOST + path,
                headers=self._headers(bearer),
                params=params,
                json=body,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                text = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AuxConnectionError(f"Could not reach AUX cloud: {err}", path=path) from err

        try:
            payload = json.loads(text)
        except ValueError as err:
            raise AuxError(
                f"AUX cloud sent something that is not JSON from {path} (HTTP {status})",
                http_status=status,
                path=path,
            ) from err

        try:
            code = int(payload.get("code"))
        except (TypeError, ValueError, AttributeError):
            code = None

        if raw:
            if code in (60008, 60106):
                raise AuxSessionExpired(f"{path}: session expired (code {code})", code=code, path=path)
            if status >= 400:
                raise AuxError(f"{path} failed (HTTP {status})", http_status=status, path=path, code=code)
            return payload

        if status >= 400 or code != 200:
            api_message = str((payload or {}).get("message") or "") if isinstance(payload, dict) else ""
            _LOGGER.debug("AUX cloud %s %s failed: HTTP %s, code %s, %s", method, path, status, code, api_message)
            err = AuxError(
                f"{path} failed (code {code}, HTTP {status}) {api_message}".strip(),
                code=code,
                http_status=status,
                path=path,
                api_message=api_message,
            )
            if path == LOGIN_PATH:
                reason = _login_failure_reason(err) or "invalid_auth"
                raise AuxAuthError(str(err), reason, code=code, http_status=status, path=path, api_message=api_message)
            if code in (9021, 9022):
                raise AuxAuthError(
                    str(err),
                    "locked" if code == 9021 else "lock_warning",
                    code=code,
                    http_status=status,
                    path=path,
                    api_message=api_message,
                )
            if _is_session_expired(err):
                raise AuxSessionExpired(str(err), code=code, http_status=status, path=path, api_message=api_message)
            raise err

        return payload.get("data")

    async def login(self) -> str:
        """Log in with email and password and keep the token."""
        async with self._login_lock:
            return await self._login_unlocked()

    async def _login_unlocked(self) -> str:
        public_key = await self._request("GET", "/app/auth/getPubkey")
        if not isinstance(public_key, str) or not public_key:
            raise AuxError("AUX cloud did not send a login key")
        body = {
            "password": encrypt_password(public_key, self._password),
            "account": encrypt_account(self._email),
            "ts": str(int(time.time() * 1000)),
            "publicKeyBase64": public_key,
        }
        data = await self._request("POST", LOGIN_PATH, body=body)
        try:
            token = data["token"]["token"]
        except (KeyError, TypeError) as err:
            raise AuxError("AUX cloud login reply had no token") from err
        user = data.get("appUser") or {}
        self.uid = str(user.get("uid") or "") or None
        self.nickname = user.get("nickName")
        self.token = token
        _LOGGER.debug("Logged in to AUX Home cloud")
        if self._on_token_change:
            self._on_token_change(token)
        return token

    async def _with_token(self, action: Callable[[str], Awaitable[Any]]) -> Any:
        """Run a request, logging in first if needed and once more if the token expired."""
        token = self.token
        if not token:
            async with self._login_lock:
                token = self.token or await self._login_unlocked()
        try:
            return await action(token)
        except AuxSessionExpired:
            _LOGGER.debug("AUX Home token expired, logging in again")
            async with self._login_lock:
                # Another request may have logged in while we waited.
                if self.token == token:
                    await self._login_unlocked()
                token = self.token
            return await action(token)

    async def get_devices(self) -> list[AuxDevice]:
        """Every air conditioner on the account, with its current status."""

        async def fetch(token: str) -> Any:
            return await self._request(
                "GET", "/app/user_device", bearer=token, params={"getStatus": "1"}
            )

        data = await self._with_token(fetch)
        devices = [AuxDevice.from_api(item) for item in find_device_dicts(data)]
        if not devices and not self._warned_empty:
            self._warned_empty = True
            # Nobody has documented how shared devices come back, so if the
            # list is empty, log its shape (keys and types only, no values)
            # to show where they might be hiding.
            _LOGGER.warning(
                "AUX Home found no air conditioners on this account. Reply shape: %s",
                describe_shape(data),
            )
        return devices

    async def get_month_usage(self, mac: str, day: str) -> dict[str, float]:
        """Daily electricity use (kWh) for the month that contains day (YYYY-MM-DD).

        AUX returns the whole month whatever range you ask for.
        """
        if not energy_device_id(mac):
            raise AuxEnergyUnavailable("this unit has no MAC address in AUX's list")

        async def fetch(token: str) -> Any:
            return await self._request(
                "GET",
                ENERGY_PATH,
                bearer=token,
                params={
                    "device_id": energy_device_id(mac),
                    "sub_index": "0",
                    "timestart": day,
                    "timeend": day,
                    "unit": "month",
                },
                raw=True,
            )

        try:
            payload = await self._with_token(fetch)
        except (AuxConnectionError, AuxAuthError, AuxSessionExpired):
            raise
        except AuxError as err:
            # A missing page or a web page instead of data means this server
            # simply doesn't have the usage endpoint.
            if err.http_status in (400, 403, 404, 405, 501) or "not JSON" in str(err):
                raise AuxEnergyUnavailable(
                    f"this AUX server doesn't seem to offer usage ({err})", http_status=err.http_status
                ) from err
            raise
        _LOGGER.debug("AUX usage reply for %s: %s", day, describe_shape(payload))
        return parse_energy(payload)

    async def control(self, device_id: str, intent: dict[str, float | int]) -> None:
        """Change one or more settings on an air conditioner."""
        clean: dict[str, float | int] = {
            key: int(value) if float(value).is_integer() else value for key, value in intent.items()
        }

        async def send(token: str) -> Any:
            return await self._request(
                "POST",
                "/app/device/v2/control",
                bearer=token,
                body={"intent": clean, "dst": 1, "deviceId": device_id},
            )

        # One command at a time per unit, at least a few seconds apart, the
        # same as AUX's own app, so none get silently dropped.
        lock = self._control_locks.setdefault(device_id, asyncio.Lock())
        async with lock:
            wait = self._last_control.get(device_id, 0.0) + self.min_control_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                await self._with_token(send)
            finally:
                self._last_control[device_id] = time.monotonic()
