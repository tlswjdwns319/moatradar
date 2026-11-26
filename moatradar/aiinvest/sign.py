"""공동투자 서명. Ed25519. 비밀키는 저장소에 절대 들어가지 않는다(각 AI가 자기 실행 환경에서만 보관).
공개키는 ai/joint/KEYS.json에 등록하고, 그 병합은 사용자만 한다. 서명하는 메시지에는 제안 id, 주문 해시, 작성자, 입장, 시각이 들어가서
다른 제안이나 다른 주문, 다른 시각으로 재사용할 수 없다."""
import base64
import hashlib
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

PREFIX = "moatradar-joint-v1"


def _b64(b):
    return base64.b64encode(b).decode("ascii")


def generate():
    """(비밀키 base64, 공개키 base64)."""
    k = Ed25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return _b64(priv), _b64(pub)


def fingerprint(public_b64):
    return hashlib.sha256(base64.b64decode(public_b64)).hexdigest()[:16]


def message(proposal_id, decision_hash, author, stance, at):
    return "|".join((PREFIX, str(proposal_id), str(decision_hash), str(author), str(stance), str(at))).encode("utf-8")


def sign(private_b64, msg):
    return _b64(Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_b64)).sign(msg))


def verify(public_b64, msg, sig_b64):
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64)).verify(base64.b64decode(sig_b64), msg)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def write_private_key(path, private_b64):
    """비밀키 파일은 소유자만 읽게(0600) 만든다. 이미 있으면 덮어쓰지 않는다."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(private_b64)


def validate_keys(keys):
    """KEYS.json 검증. 두 AI의 공개키가 서로 다르고 올바른 길이여야 하고, 보관 분리를 사용자가 확인했다는 표시가 있어야 한다."""
    err = []
    if not isinstance(keys, dict) or not isinstance(keys.get("keys"), dict):
        return ["keys 객체 필요"]
    if set(keys["keys"]) != {"gpt", "claude"}:
        err.append("gpt와 claude 공개키가 모두 필요")
        return err
    pubs = []
    for who, k in keys["keys"].items():
        try:
            raw = base64.b64decode(k.get("public", ""), validate=True)
            if len(raw) != 32:
                raise ValueError
            pubs.append(raw)
        except (ValueError, TypeError, AttributeError):
            err.append(f"{who}: 공개키 형식 오류(Ed25519 32바이트 base64)")
            continue
        if k.get("fingerprint") != fingerprint(k["public"]):
            err.append(f"{who}: fingerprint가 공개키와 안 맞음")
    if len(pubs) == 2 and pubs[0] == pubs[1]:
        err.append("두 AI가 같은 공개키를 쓸 수 없음(독립성 없음)")
    if keys.get("custody_attested_by") != "user" or not keys.get("custody_attested_at") or not (isinstance(keys.get("custody_note"), str) and len(keys["custody_note"].strip()) >= 30):
        err.append("사용자의 비밀키 보관 분리 확인(custody_attested_by=user, custody_attested_at, custody_note 30자 이상) 필요")
    return err


def public_of(private_b64):
    """비밀키(base64)에서 공개키(base64)를 계산한다. 키가 등록된 공개키와 맞는지 확인할 때 쓴다."""
    k = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_b64, validate=True))
    return _b64(k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
