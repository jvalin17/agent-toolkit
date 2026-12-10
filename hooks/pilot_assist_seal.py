#!/usr/bin/env python3
"""Where the pilot-assist exam is kept, and what keeps the agent out of it.

The exam is a set of tests written by a separate agent before the code exists.
The agent that builds the feature must not read it, so it is stored encrypted:

- the exam itself: ``.session/pilot-assist/exam.sealed`` in the project;
- its key and its state: ``~/.agent-toolkit/exams/<project id>/``, outside the
  project and under the hook protection that folder already has.

The state names the digest of the sealed file, so a file that was deleted,
replaced or rolled back to an older copy is noticed and not run.

The cipher is built from the standard library only (HMAC-SHA256 as a keystream
in counter mode, then an HMAC over the result). The toolkit installs nothing,
so there is no AES to call. This keeps a file that `cat` can print from being
read; it is not meant to withstand someone who holds the key, and an agent that
sets out to reach a file on its own machine can reach the key. Signed mode in
CI remains the backstop for that.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Optional

SEALED_RELATIVE = Path(".session") / "pilot-assist" / "exam.sealed"
TOOLKIT_HOME = ".agent-toolkit"
STORE_FOLDER = "exams"
KEY_NAME = "exam.key"
STATE_NAME = "state.json"
MAGIC = b"ATKEXAM1"
NONCE_BYTES = 16
TAG_BYTES = 32
BLOCK_BYTES = 32
KEY_BYTES = 32
MAX_SEALED_BYTES = 20_000_000


class SealBroken(Exception):
    """The sealed exam cannot be trusted or opened; the message says why."""


def _home(home: Optional[Path] = None) -> Path:
    return Path(home) if home else Path(os.environ.get("HOME") or os.path.expanduser("~"))


def project_id(project_dir: Path) -> str:
    return hashlib.sha256(os.path.realpath(str(project_dir)).encode("utf-8")).hexdigest()[:20]


def store_dir(project_dir: Path, home: Optional[Path] = None) -> Path:
    return _home(home) / TOOLKIT_HOME / STORE_FOLDER / project_id(project_dir)


def _write_private(path: Path, data: bytes) -> None:
    """Write ``data`` so that no other account can read it, replacing the file in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    draft = path.with_name(path.name + ".new")
    descriptor = os.open(str(draft), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.replace(draft, path)


def load_key(project_dir: Path, home: Optional[Path] = None, create: bool = False) -> bytes:
    path = store_dir(project_dir, home) / KEY_NAME
    try:
        key = path.read_bytes()
    except FileNotFoundError:
        if not create:
            raise SealBroken("the exam's key is missing from the toolkit's home folder") from None
        key = secrets.token_bytes(KEY_BYTES)
        _write_private(path, key)
        return key
    except OSError as exc:
        raise SealBroken(f"the exam's key could not be read ({exc})") from exc
    if len(key) != KEY_BYTES:
        raise SealBroken("the exam's key is not the size it was written with")
    return key


def _derive(key: bytes, purpose: bytes) -> bytes:
    return hmac.new(key, purpose, hashlib.sha256).digest()


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = []
    for counter in range((length + BLOCK_BYTES - 1) // BLOCK_BYTES):
        blocks.append(hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest())
    return b"".join(blocks)[:length]


def _xor(data: bytes, stream: bytes) -> bytes:
    if not data:
        return b""
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(data), "big")


def encrypt(key: bytes, plain: bytes) -> bytes:
    nonce = secrets.token_bytes(NONCE_BYTES)
    stream = _keystream(_derive(key, b"encrypt"), nonce, len(plain))
    body = MAGIC + nonce + _xor(plain, stream)
    return body + hmac.new(_derive(key, b"authenticate"), body, hashlib.sha256).digest()


def decrypt(key: bytes, sealed: bytes) -> bytes:
    if len(sealed) < len(MAGIC) + NONCE_BYTES + TAG_BYTES or not sealed.startswith(MAGIC):
        raise SealBroken("the sealed exam is not a file this toolkit wrote")
    body, tag = sealed[:-TAG_BYTES], sealed[-TAG_BYTES:]
    expected = hmac.new(_derive(key, b"authenticate"), body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise SealBroken("the sealed exam was changed after it was sealed, or the key is not its key")
    nonce = body[len(MAGIC):len(MAGIC) + NONCE_BYTES]
    cipher = body[len(MAGIC) + NONCE_BYTES:]
    stream = _keystream(_derive(key, b"encrypt"), nonce, len(cipher))
    return _xor(cipher, stream)


# --- State: kept beside the key, never in the project ---------------------------


def read_state_empty() -> dict:
    return {"digest": "", "parts": {}, "passed_before": [], "interface": [], "history": []}


def read_state(project_dir: Path, home: Optional[Path] = None) -> dict:
    """The exam's state; an empty one when no exam was ever sealed for this project."""
    path = store_dir(project_dir, home) / STATE_NAME
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return read_state_empty()
    except (OSError, ValueError) as exc:
        raise SealBroken(f"the exam's state could not be read ({exc})") from exc
    if not isinstance(state, dict) or not isinstance(state.get("parts"), dict):
        raise SealBroken("the exam's state is not in the form it was written in")
    for key, empty in (("digest", ""), ("passed_before", []), ("interface", []), ("history", [])):
        state.setdefault(key, empty)
    return state


def write_state(project_dir: Path, state: dict, home: Optional[Path] = None) -> None:
    data = json.dumps(state, indent=2, sort_keys=True).encode("utf-8")
    _write_private(store_dir(project_dir, home) / STATE_NAME, data)


# --- The sealed file ---------------------------------------------------------------


def exam_exists(project_dir: Path, home: Optional[Path] = None) -> bool:
    """True when an exam was sealed for this project, whether or not its file is still there."""
    return bool(read_state(project_dir, home)["parts"])


def read_exam(project_dir: Path, home: Optional[Path] = None) -> dict:
    """The exam in the clear: ``{"parts": [...]}``. Raises SealBroken when it cannot be trusted."""
    state = read_state(project_dir, home)
    path = Path(project_dir) / SEALED_RELATIVE
    if not state["parts"]:
        if path.exists():
            raise SealBroken("a sealed exam is in the project but the toolkit has no record of sealing it")
        return {"parts": []}
    try:
        sealed = path.read_bytes()
    except FileNotFoundError:
        if "pending_digest" in state and not state["digest"]:
            # The very first seal was cut short before its file was written: there is no exam yet.
            write_state(project_dir, read_state_empty(), home)
            return {"parts": []}
        raise SealBroken(f"the sealed exam is gone from {SEALED_RELATIVE}") from None
    except OSError as exc:
        raise SealBroken(f"the sealed exam could not be read ({exc})") from exc
    if len(sealed) > MAX_SEALED_BYTES:
        raise SealBroken("the sealed exam is larger than this toolkit writes")
    found = hashlib.sha256(sealed).hexdigest()
    # While a part is being sealed the state names both files: the one there was and the one to come.
    if found not in (state["digest"], state.get("pending_digest")):
        raise SealBroken("the sealed exam is not the file that was last sealed (replaced or rolled back)")
    plain = decrypt(load_key(project_dir, home), sealed)
    try:
        exam = json.loads(plain.decode("utf-8"))
    except ValueError as exc:
        raise SealBroken(f"the sealed exam opened but does not hold an exam ({exc})") from exc
    if not isinstance(exam, dict) or not isinstance(exam.get("parts"), list):
        raise SealBroken("the sealed exam opened but does not hold an exam")
    if "pending_digest" in state:
        _finish_interrupted_seal(project_dir, state, exam, found, home)
    return exam


def _finish_interrupted_seal(project_dir: Path, state: dict, exam: dict, found: str, home: Optional[Path]) -> None:
    """A seal was cut short between its two writes: make the state agree with the file that is there."""
    in_file = {part.get("slab") for part in exam["parts"]}
    state["parts"] = {slab: entry for slab, entry in state["parts"].items() if slab in in_file}
    state["digest"] = found
    del state["pending_digest"]
    write_state(project_dir, state, home)


def write_exam(project_dir: Path, exam: dict, state: dict, home: Optional[Path] = None) -> None:
    """Seal ``exam`` and write the state that names the new file.

    Three writes: the state naming both the old and the new file, the file,
    then the state naming only the new one. Cut short anywhere, the next read
    finds a file the state names and settles on it (``_finish_interrupted_seal``).
    """
    key = load_key(project_dir, home, create=True)
    sealed = encrypt(key, json.dumps(exam, sort_keys=True).encode("utf-8"))
    state["pending_digest"] = hashlib.sha256(sealed).hexdigest()
    write_state(project_dir, state, home)
    path = Path(project_dir) / SEALED_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".new")
    draft.write_bytes(sealed)
    os.replace(draft, path)
    state["digest"] = state.pop("pending_digest")
    write_state(project_dir, state, home)


def discard(project_dir: Path, home: Optional[Path] = None) -> None:
    """For the user: remove the sealed exam, its key and its state. The way out of a broken seal."""
    import shutil

    (Path(project_dir) / SEALED_RELATIVE).unlink(missing_ok=True)
    shutil.rmtree(store_dir(project_dir, home), ignore_errors=True)
