"""Cryptographic whitening: SHA-256 counter mode, HKDF helpers, CSPRNG bytes."""
from __future__ import annotations

import hashlib
import hmac
import os
import struct
from typing import Optional

DEFAULT_SALT_BYTES = 32
DEFAULT_CHUNK_BYTES = 64
DEFAULT_DIGEST_BYTES = 32


def generate_salt(n: int = DEFAULT_SALT_BYTES) -> bytes:
    """Generate a private salt with the OS CSPRNG (never persist it)."""
    return os.urandom(n)


def sha256_counter_whiten(raw_bytes: bytes, n_output_bytes: int,
                          salt: Optional[bytes] = None,
                          chunk_bytes: int = DEFAULT_CHUNK_BYTES,
                          digest_bytes: int = DEFAULT_DIGEST_BYTES) -> tuple[bytes, dict]:
    """SHA-256 counter-mode whitening of a physical raw byte stream.

    block_i = SHA256(salt || counter_i(big-endian u64) || raw_bytes[i*chunk:(i+1)*chunk])
    Each block consumes a distinct raw chunk; no raw chunk is reused.
    If ``salt`` is None a fresh 32-byte os.urandom salt is generated and kept
    only in memory (never returned, never written by this module).
    """
    if n_output_bytes <= 0:
        raise ValueError("n_output_bytes must be positive")
    if digest_bytes != 32:
        raise ValueError("SHA-256 digest size is 32 bytes")
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be positive")
    if salt is None:
        salt = os.urandom(DEFAULT_SALT_BYTES)
    if not isinstance(salt, (bytes, bytearray)) or len(salt) < 16:
        raise ValueError("salt must be bytes of length >= 16")
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise TypeError("raw_bytes must be bytes")

    n_blocks = (n_output_bytes + digest_bytes - 1) // digest_bytes
    needed_raw = n_blocks * chunk_bytes
    if len(raw_bytes) < needed_raw:
        raise ValueError(
            f"insufficient raw bytes: need {needed_raw} for {n_blocks} blocks, got {len(raw_bytes)}")

    out = bytearray()
    salt16 = bytes(salt)
    for i in range(n_blocks):
        h = hashlib.sha256()
        h.update(salt16)
        h.update(struct.pack(">Q", i))
        h.update(raw_bytes[i * chunk_bytes:(i + 1) * chunk_bytes])
        out.extend(h.digest())
    out = bytes(out[:n_output_bytes])
    info = {
        "algorithm": "SHA-256 counter mode (salt || counter_be64 || raw_chunk)",
        "digest_bytes": digest_bytes,
        "chunk_bytes": chunk_bytes,
        "hash_blocks": n_blocks,
        "raw_bytes_consumed": needed_raw,
        "output_bytes": n_output_bytes,
        "salt_length_bytes": len(salt16),
        "salt_generated_in_memory": True,
        "salt_persisted": False,
    }
    return out, info


# ---------------------------------------------------------------------------
# HKDF (RFC 5869) helpers built on hashlib/hmac, for alternative whitening
# ---------------------------------------------------------------------------
def hkdf_extract(salt: bytes, ikm: bytes, hash_name: str = "sha256") -> bytes:
    if not salt:
        salt = b"\x00" * hashlib.new(hash_name).digest_size
    return hmac.new(salt, ikm, hash_name).digest()


def hkdf_expand(prk: bytes, length: int, info: bytes = b"", hash_name: str = "sha256") -> bytes:
    digest_len = hashlib.new(hash_name).digest_size
    n = (length + digest_len - 1) // digest_len
    if n > 255:
        raise ValueError("hkdf_expand: length too large")
    t = b""
    okm = bytearray()
    for i in range(1, n + 1):
        t = hmac.new(prk, t + info + bytes([i]), hash_name).digest()
        okm.extend(t)
    return bytes(okm[:length])


def hkdf_whiten(raw_bytes: bytes, n_output_bytes: int, salt: Optional[bytes] = None,
                info: bytes = b"lightyear-moment:v1:hkdf:whiten") -> tuple[bytes, dict]:
    """HKDF-based whitening alternative: HKDF-Extract(raw, salt) -> HKDF-Expand."""
    if salt is None:
        salt = os.urandom(DEFAULT_SALT_BYTES)
    prk = hkdf_extract(salt, raw_bytes)
    out = hkdf_expand(prk, n_output_bytes, info)
    # do not return prk or salt
    return out, {
        "algorithm": "HKDF-SHA256 (extract raw_bytes with private salt, expand)",
        "output_bytes": n_output_bytes,
        "salt_length_bytes": len(salt),
        "salt_persisted": False,
    }


def csprng_bytes(n: int) -> bytes:
    """Direct OS CSPRNG bytes (used by the ablation control group)."""
    if n <= 0:
        raise ValueError("n must be positive")
    return os.urandom(n)

# ---------------------------------------------------------------------------
# Stage-2 domain-separated SHA-256 counter mode and CSPRNG expansion
# ---------------------------------------------------------------------------
def sha256_counter_whiten_v2(raw_bytes: bytes, n_output_bytes: int,
                             salt: Optional[bytes] = None,
                             domain_sep: bytes = b"lightyear-moment:v1:whiten:sha256-ctr",
                             chunk_bytes: int = DEFAULT_CHUNK_BYTES,
                             digest_bytes: int = DEFAULT_DIGEST_BYTES) -> tuple[bytes, dict]:
    """Domain-separated SHA-256 counter-mode whitening (stage 2).

    For block i:
        digest_i = SHA256(domain_sep || raw_chunk_i || salt || counter_i_be64)

    Each block consumes a distinct ``chunk_bytes`` slice of the purified raw
    stream; raw chunks are never reused.  A fresh 32-byte ``os.urandom`` salt is
    generated in memory when ``salt`` is None and is never returned or written.
    """
    if n_output_bytes <= 0:
        raise ValueError("n_output_bytes must be positive")
    if digest_bytes != 32:
        raise ValueError("SHA-256 digest size is 32 bytes")
    if chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be positive")
    if not isinstance(domain_sep, (bytes, bytearray)) or len(domain_sep) == 0:
        raise ValueError("domain_sep must be non-empty bytes")
    if salt is None:
        salt = os.urandom(DEFAULT_SALT_BYTES)
        salt_source = "os.urandom(32) generated in memory"
        salt_generated = True
    else:
        salt_source = "caller-provided reproducible salt (value not logged)"
        salt_generated = False
    if not isinstance(salt, (bytes, bytearray)) or len(salt) < 16:
        raise ValueError("salt must be bytes of length >= 16")
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise TypeError("raw_bytes must be bytes")

    n_blocks = (n_output_bytes + digest_bytes - 1) // digest_bytes
    needed_raw = n_blocks * chunk_bytes
    if len(raw_bytes) < needed_raw:
        raise ValueError(
            f"insufficient purified raw bytes: need {needed_raw} for {n_blocks} hash blocks, got {len(raw_bytes)}")

    domain = bytes(domain_sep)
    salt_b = bytes(salt)
    out = bytearray()
    for i in range(n_blocks):
        h = hashlib.sha256()
        h.update(domain)
        h.update(raw_bytes[i * chunk_bytes:(i + 1) * chunk_bytes])
        h.update(salt_b)
        h.update(struct.pack(">Q", i))
        out.extend(h.digest())
    info = {
        "algorithm": "SHA-256 counter mode: SHA256(domain_sep || raw_chunk || salt || counter_be64)",
        "domain_sep_ascii": domain.decode("utf-8", errors="replace"),
        "digest_bytes": digest_bytes,
        "chunk_bytes": chunk_bytes,
        "hash_blocks": n_blocks,
        "raw_bytes_consumed": needed_raw,
        "output_bytes": n_output_bytes,
        "salt_length_bytes": len(salt_b),
        "salt_source": salt_source,
        "salt_generated_in_memory": salt_generated,
        "salt_persisted": False,
        "raw_chunk_reuse": False,
    }
    return bytes(out[:n_output_bytes]), info


class StreamingSHA256CounterWhiten:
    """Incremental equivalent of :func:`sha256_counter_whiten_v2`.

    Raw bytes can be fed in arbitrary chunk sizes; the class buffers only up to
    one ``chunk_bytes`` block plus the requested (small) whitened output.  This
    lets large observations be purified/whitened chunk-by-chunk without loading
    the full raw payload or full purified byte stream into memory.
    """

    def __init__(self, n_output_bytes: int, salt: Optional[bytes] = None,
                 domain_sep: bytes = b"lightyear-moment:v1:whiten:sha256-ctr",
                 chunk_bytes: int = DEFAULT_CHUNK_BYTES,
                 digest_bytes: int = DEFAULT_DIGEST_BYTES):
        if n_output_bytes <= 0:
            raise ValueError("n_output_bytes must be positive")
        if digest_bytes != 32:
            raise ValueError("SHA-256 digest size is 32 bytes")
        if chunk_bytes <= 0:
            raise ValueError("chunk_bytes must be positive")
        if not isinstance(domain_sep, (bytes, bytearray)) or len(domain_sep) == 0:
            raise ValueError("domain_sep must be non-empty bytes")
        if salt is None:
            salt = os.urandom(DEFAULT_SALT_BYTES)
            salt_source = "os.urandom(32) generated in memory"
            salt_generated = True
        else:
            salt_source = "caller-provided reproducible salt (value not logged)"
            salt_generated = False
        if not isinstance(salt, (bytes, bytearray)) or len(salt) < 16:
            raise ValueError("salt must be bytes of length >= 16")

        self.n_output_bytes = int(n_output_bytes)
        self.domain_sep = bytes(domain_sep)
        self.salt = bytes(salt)
        self.salt_source = salt_source
        self.salt_generated = salt_generated
        self.chunk_bytes = int(chunk_bytes)
        self.digest_bytes = int(digest_bytes)
        self.n_blocks = (self.n_output_bytes + self.digest_bytes - 1) // self.digest_bytes
        self.needed_raw = self.n_blocks * self.chunk_bytes
        self._buffer = bytearray()
        self._blocks_done = 0
        self._raw_fed = 0
        self._out = bytearray()

    @property
    def finished(self) -> bool:
        return self._blocks_done >= self.n_blocks

    @property
    def bytes_still_needed(self) -> int:
        if self.finished:
            return 0
        return self.needed_raw - self._raw_fed - len(self._buffer)

    def update(self, raw_chunk: bytes | bytearray | memoryview) -> None:
        if self.finished or not raw_chunk:
            return
        view = bytes(raw_chunk)
        # Only keep bytes that can still contribute to required hash blocks.
        allowed = self.needed_raw - self._raw_fed
        if len(view) > allowed:
            view = view[:allowed]
        self._raw_fed += len(view)
        self._buffer.extend(view)
        while len(self._buffer) >= self.chunk_bytes and self._blocks_done < self.n_blocks:
            block = bytes(self._buffer[:self.chunk_bytes])
            del self._buffer[:self.chunk_bytes]
            h = hashlib.sha256()
            h.update(self.domain_sep)
            h.update(block)
            h.update(self.salt)
            h.update(struct.pack(">Q", self._blocks_done))
            self._out.extend(h.digest())
            self._blocks_done += 1
        if self.finished:
            self._buffer.clear()

    def finish(self) -> tuple[bytes, dict]:
        if self._blocks_done < self.n_blocks:
            raise ValueError(
                f"insufficient purified raw bytes: need {self.needed_raw} for {self.n_blocks} hash blocks, "
                f"got {self._raw_fed} (remaining {self.bytes_still_needed})")
        out = bytes(self._out[:self.n_output_bytes])
        info = {
            "algorithm": "SHA-256 counter mode: SHA256(domain_sep || raw_chunk || salt || counter_be64)",
            "domain_sep_ascii": self.domain_sep.decode("utf-8", errors="replace"),
            "digest_bytes": self.digest_bytes,
            "chunk_bytes": self.chunk_bytes,
            "hash_blocks": self.n_blocks,
            "raw_bytes_consumed": self.needed_raw,
            "output_bytes": self.n_output_bytes,
            "salt_length_bytes": len(self.salt),
            "salt_source": self.salt_source,
            "salt_generated_in_memory": self.salt_generated,
            "salt_persisted": False,
            "raw_chunk_reuse": False,
            "streaming": True,
        }
        return out, info


def sha256_counter_whiten_v2_stream(chunks, n_output_bytes: int,
                                    salt: Optional[bytes] = None,
                                    domain_sep: bytes = b"lightyear-moment:v1:whiten:sha256-ctr",
                                    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
                                    digest_bytes: int = DEFAULT_DIGEST_BYTES) -> tuple[bytes, dict]:
    """Feed an iterable of raw byte chunks to :class:`StreamingSHA256CounterWhiten`."""
    w = StreamingSHA256CounterWhiten(n_output_bytes, salt=salt, domain_sep=domain_sep,
                                     chunk_bytes=chunk_bytes, digest_bytes=digest_bytes)
    for c in chunks:
        w.update(c)
        if w.finished:
            break
    return w.finish()


def csprng_expand_whiten(physical_raw_bytes: bytes, n_output_bytes: int,
                         salt: Optional[bytes] = None,
                         domain_sep: bytes = b"lightyear-moment:v1:csprng-expand:hkdf-sha256") -> tuple[bytes, dict]:
    """Expand physical entropy into arbitrary output length with an HKDF PRF.

    ``PRK = HKDF-Extract(salt, physical_raw_bytes)`` (RFC 5869, SHA-256) is used
    as the key of a counter-mode HMAC-SHA256 generator:
        block_i = HMAC-SHA256(PRK, domain_sep || counter_i_be64)
    This is an explicit CSPRNG-style expansion step: output bytes are derived
    from a physical-entropy-seeded key, not one-for-one from raw samples.
    Salt/PRK are never returned, logged or persisted.
    """
    if n_output_bytes <= 0:
        raise ValueError("n_output_bytes must be positive")
    if not isinstance(physical_raw_bytes, (bytes, bytearray)) or len(physical_raw_bytes) == 0:
        raise ValueError("physical_raw_bytes must be non-empty bytes")
    if not isinstance(domain_sep, (bytes, bytearray)) or len(domain_sep) == 0:
        raise ValueError("domain_sep must be non-empty bytes")
    if salt is None:
        salt = os.urandom(DEFAULT_SALT_BYTES)
        salt_source = "os.urandom(32) generated in memory"
        salt_generated = True
    else:
        salt_source = "caller-provided reproducible salt (value not logged)"
        salt_generated = False
    if not isinstance(salt, (bytes, bytearray)) or len(salt) < 16:
        raise ValueError("salt must be bytes of length >= 16")

    prk = hkdf_extract(bytes(salt), bytes(physical_raw_bytes), "sha256")
    n_blocks = (n_output_bytes + 31) // 32
    out = bytearray()
    for i in range(n_blocks):
        msg = bytes(domain_sep) + struct.pack(">Q", i)
        out.extend(hmac.new(prk, msg, "sha256").digest())
    info = {
        "algorithm": "HKDF-SHA256 extract -> HMAC-SHA256(PRK, domain_sep || counter_be64) counter-mode expansion",
        "domain_sep_ascii": bytes(domain_sep).decode("utf-8", errors="replace"),
        "physical_entropy_bytes": len(physical_raw_bytes),
        "prk_derivation": "HKDF-Extract(salt, physical_raw_bytes, SHA-256)",
        "hash_blocks": n_blocks,
        "output_bytes": n_output_bytes,
        "salt_length_bytes": len(salt),
        "salt_source": salt_source,
        "salt_generated_in_memory": salt_generated,
        "salt_persisted": False,
        "seed_or_prk_exposed": False,
        "one_raw_byte_per_output_byte": False,
    }
    return bytes(out[:n_output_bytes]), info
