"""从运行中的微信进程里只读提取 SQLCipher 4 数据库密钥。

为什么需要这一步
----------------
微信 4.x 的本地库由 WCDB + SQLCipher 4 加密（AES-256-CBC、
HMAC-SHA512、page 4096、reserve 80），**每个库一把独立的 32 字节
raw key**。这些 key 只在微信运行期间存在于进程内存，磁盘上没有可直接
使用的副本 —— `%APPDATA%\\Tencent\\xwechat\\login\\<wxid>\\key_info.dat`
那一类文件里是加密/哈希后的副本，拿去解密会对不上 HMAC。

微信 4.1.10 之后，内存里也不再保留 `x'<key><salt>'` 这种可扫字符串，
所以旧式"扫 hex 字符串"的做法会一无所获。这里的做法是找 WCDB 的
`com.Tencent.WCDB.Config.Cipher` 配置对象，读出它持有的
XOR 混淆 blob，解出 (key, salt) 对。

验收标准
--------
不信任"在某个偏移找到的 32 字节"。每个候选都必须通过
SQLCipher 首页 HMAC-SHA512 校验才算数（见 `page1_hmac_ok`）。

版本敏感
--------
对象偏移（0x28 / 0x88 / 0x08 / 0x10）与 XOR mask 随微信版本变化。
微信大版本升级后如果本模块扫不到 key，改这几个常量即可；
`scripts/wechat_init.py` 会把结果打印出来便于判断。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import hmac as hmac_mod
import os
import re
import struct
import subprocess

PAGE_SZ = 4096
KEY_SZ = 32
SALT_SZ = 16
RESERVE_SZ = 80  # IV(16) + HMAC-SHA512(64)

# ---- 版本相关的扫描参数（微信 4.2.0.53 上验证通过） ----
CONFIG_CIPHER_NEEDLE = b"com.Tencent.WCDB.Config.Cipher"
CONFIG_CIPHER_MASK = bytes.fromhex(
    "d2c7442458020000004889442450488b"
    "450048844c2448488944254048584c24"
)
NODE_BACK = 0x10
CONFIG_PTR_OFFSET = 0x28
BLOB_OBJECT_OFFSET = 0x88
BLOB_PTR_OFFSET = 0x08
BLOB_LEN_OFFSET = 0x10
BLOB_MAX = 1024

MAX_USER_ADDRESS = 0x7FFFFFFFFFFF
READABLE_PROTECT = {0x02, 0x04, 0x20, 0x40, 0x80}

CONFIG_KEY_RE = re.compile(rb"[xX]'([0-9a-fA-F]{64,192})'")
LEGACY_HEX_RE = re.compile(rb"[xX]'([0-9a-fA-F]{64,192})'")

# 这套偏移/mask 在下列版本上验证通过（换版本要重新核对，见模块顶部说明）。
VERIFIED_VERSIONS = ("4.2.0.53", "4.2.1.52", "4.2.1.57")


def detect_weixin_version() -> str:
    """从安装目录名猜微信版本（`...\\Tencent\\Weixin\\4.2.0.53\\`）。

    只是用来在失败时给出可读的诊断，不参与扫描逻辑。
    """
    candidates: list[tuple[tuple[int, ...], str]] = []
    for base in (
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
    ):
        parent = os.path.join(base, "Tencent", "Weixin")
        try:
            names = os.listdir(parent)
        except OSError:
            continue
        for name in names:
            parts = name.split(".")
            if len(parts) != 4 or not all(p.isdigit() for p in parts):
                continue
            if os.path.isfile(os.path.join(parent, name, "Weixin.dll")):
                candidates.append((tuple(int(p) for p in parts), name))
    if not candidates:
        return ""
    candidates.sort()
    return candidates[-1][1]


# ======================================================================
# SQLCipher 4 校验 / 解密（与 wechat-cli 的 core/crypto.py 同一套口径）
# ======================================================================
def derive_mac_key(enc_key: bytes, salt: bytes) -> bytes:
    """SQLCipher 4：mac_key = PBKDF2-HMAC-SHA512(enc_key, salt^0x3A, 2 轮)。"""
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SZ)


def page1_hmac_ok(enc_key: bytes, page1: bytes) -> bool:
    """用首页 HMAC 判断一把 key 是否属于这个库。"""
    if len(enc_key) != KEY_SZ or len(page1) < PAGE_SZ:
        return False
    mac_key = derive_mac_key(enc_key, page1[:SALT_SZ])
    digest = hmac_mod.new(mac_key, page1[SALT_SZ:PAGE_SZ - RESERVE_SZ + 16], hashlib.sha512)
    digest.update(struct.pack("<I", 1))
    return hmac_mod.compare_digest(digest.digest(), page1[PAGE_SZ - 64:PAGE_SZ])


# ======================================================================
# 数据库清单
# ======================================================================
def collect_databases(db_dir) -> list[dict]:
    """收所有 .db 及其首页（salt 在首页前 16 字节）。"""
    out: list[dict] = []
    root = os.fspath(db_dir)
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.endswith(".db") or name.endswith(("-wal", "-shm")):
                continue
            path = os.path.join(dirpath, name)
            try:
                size = os.path.getsize(path)
                if size < PAGE_SZ:
                    continue
                with open(path, "rb") as f:
                    page1 = f.read(PAGE_SZ)
            except OSError:
                continue
            if len(page1) < PAGE_SZ:
                continue
            rel = os.path.relpath(path, root)
            out.append(
                {
                    "rel": rel,
                    "path": path,
                    "size": size,
                    "salt": page1[:SALT_SZ],
                    "page1": page1,
                }
            )
    out.sort(key=lambda d: d["rel"])
    return out


# ======================================================================
# 进程内存读取
# ======================================================================
class _MemoryBasicInformation(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wt.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
    ]


_kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None
if _kernel32 is not None:
    _kernel32.ReadProcessMemory.argtypes = [
        wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]


def list_weixin_pids() -> list[int]:
    """用 tasklist 找 Weixin.exe，按内存占用降序（主进程通常最大）。"""
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    pids: list[tuple[int, int]] = []
    for line in (r.stdout or "").splitlines():
        parts = [p.strip('"') for p in line.strip().split('","')]
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[1])
        except ValueError:
            continue
        mem = parts[4].replace(",", "").replace("K", "").strip()
        try:
            pids.append((pid, int(mem or 0)))
        except ValueError:
            pids.append((pid, 0))
    pids.sort(key=lambda x: x[1], reverse=True)
    return [pid for pid, _ in pids]


def _open_process(pid: int):
    return _kernel32.OpenProcess(0x0400 | 0x0010, False, pid)


def _read(h, addr: int, size: int) -> bytes:
    if addr <= 0 or addr > MAX_USER_ADDRESS or size <= 0 or size > (1 << 24):
        return b""
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t(0)
    ok = _kernel32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
    return buf.raw[: got.value] if ok else b""


def _regions(h) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    addr = 0
    mbi = _MemoryBasicInformation()
    while addr < MAX_USER_ADDRESS:
        if not _kernel32.VirtualQueryEx(
            h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)
        ):
            break
        if mbi.State == 0x1000 and mbi.Protect in READABLE_PROTECT:
            out.append((mbi.BaseAddress or 0, mbi.RegionSize))
        nxt = (mbi.BaseAddress or 0) + mbi.RegionSize
        if nxt <= addr:
            break
        addr = nxt
    return out


def _iter_chunks(h, regions, chunk_size: int = 8 * 1024 * 1024):
    buf = ctypes.create_string_buffer(chunk_size)
    for base, size in regions:
        pos = 0
        while pos < size:
            chunk = min(chunk_size, size - pos)
            got = ctypes.c_size_t(0)
            ok = _kernel32.ReadProcessMemory(
                h, ctypes.c_void_p(base + pos), buf, chunk, ctypes.byref(got)
            )
            if ok and got.value:
                yield base + pos, buf.raw[: got.value]
            pos += chunk


def _u64(data: bytes, off: int) -> int:
    if len(data) < off + 8:
        return 0
    return struct.unpack_from("<Q", data, off)[0]


def _xor_repeat(data: bytes, mask: bytes) -> bytes:
    if not mask:
        return data
    return bytes(b ^ mask[i % len(mask)] for i, b in enumerate(data))


# ======================================================================
# 扫描
# ======================================================================
def _find_needles(h, regions) -> list[int]:
    addrs: list[int] = []
    for base, data in _iter_chunks(h, regions):
        i = data.find(CONFIG_CIPHER_NEEDLE)
        while i >= 0:
            addrs.append(base + i)
            i = data.find(CONFIG_CIPHER_NEEDLE, i + 1)
    return addrs


def _blobs_from_config_objects(h, regions, needles) -> list[bytes]:
    """顺着 (指针, 长度) 对找到 Config.Cipher 对象，读出它持有的 blob。"""
    patterns = []
    seen = set()
    for addr in needles:
        pat = struct.pack("<QQ", addr, len(CONFIG_CIPHER_NEEDLE))
        if pat not in seen:
            seen.add(pat)
            patterns.append(pat)

    blobs: list[bytes] = []
    seen_blobs: set[tuple[int, int]] = set()
    for base, data in _iter_chunks(h, regions):
        for pat in patterns:
            pos = data.find(pat)
            while pos >= 0:
                qaddr = base + pos
                node = _read(h, qaddr - NODE_BACK, 0x50)
                if (
                    len(node) >= 0x40
                    and _u64(node, 0x10) in needles
                    and _u64(node, 0x18) == len(CONFIG_CIPHER_NEEDLE)
                ):
                    config_ptr = _u64(node, CONFIG_PTR_OFFSET)
                    if 0x10000 <= config_ptr < MAX_USER_ADDRESS:
                        obj = _read(h, config_ptr + BLOB_OBJECT_OFFSET, 0x28)
                        if len(obj) >= 0x18:
                            data_ptr = _u64(obj, BLOB_PTR_OFFSET)
                            data_len = _u64(obj, BLOB_LEN_OFFSET)
                            if 0 < data_len <= BLOB_MAX and 0x10000 <= data_ptr < MAX_USER_ADDRESS:
                                ident = (data_ptr, int(data_len))
                                if ident not in seen_blobs:
                                    seen_blobs.add(ident)
                                    blob = _read(h, data_ptr, int(data_len))
                                    if blob and len(blob) == data_len:
                                        blobs.append(blob)
                pos = data.find(pat, pos + 1)
    return blobs


def _candidate_keys(blobs: list[bytes]) -> list[bytes]:
    """从 blob 里抽 32 字节候选（去混淆后是 x'<key><salt>'）。"""
    out: list[bytes] = []
    seen: set[bytes] = set()
    for blob in blobs:
        for mask in (CONFIG_CIPHER_MASK, b""):
            decoded = _xor_repeat(blob, mask)
            for m in CONFIG_KEY_RE.finditer(decoded):
                run = m.group(1).decode("ascii", "ignore").lower()
                starts = [0]
                if len(run) > 96:
                    starts.extend(range(0, len(run) - 63, 32))
                    starts.append(len(run) - 64)
                for st in starts:
                    if st < 0 or st + 64 > len(run):
                        continue
                    try:
                        key = bytes.fromhex(run[st:st + 64])
                    except ValueError:
                        continue
                    if len(set(key)) < 15 or key == b"\x00" * KEY_SZ:
                        continue
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(key)
    return out


def _legacy_candidate_keys(h, regions) -> list[bytes]:
    """旧版本兼容：内存里直接有 x'<key>' 字符串。"""
    out: list[bytes] = []
    seen: set[bytes] = set()
    for _base, data in _iter_chunks(h, regions):
        for m in LEGACY_HEX_RE.finditer(data):
            run = m.group(1).decode("ascii", "ignore").lower()
            for st in (0, len(run) - 64):
                if st < 0 or st + 64 > len(run):
                    continue
                try:
                    key = bytes.fromhex(run[st:st + 64])
                except ValueError:
                    continue
                if len(set(key)) < 15 or key in seen:
                    continue
                seen.add(key)
                out.append(key)
    return out


def extract_keys(db_dir, log=print) -> dict[str, dict]:
    """扫描微信内存，返回 {相对路径: {enc_key, salt, size_mb}}。

    只返回通过首页 HMAC 校验的 key；找不到就抛 RuntimeError。
    """
    if os.name != "nt":
        raise RuntimeError("当前只实现了 Windows 的密钥提取")

    databases = collect_databases(db_dir)
    if not databases:
        raise RuntimeError(f"在 {db_dir} 下没找到可解密的 .db 文件")
    log(f"[wechat] 数据库 {len(databases)} 个，{len({d['salt'].hex() for d in databases})} 个不同 salt")

    by_salt: dict[str, list[dict]] = {}
    for d in databases:
        by_salt.setdefault(d["salt"].hex(), []).append(d)
    missing = set(by_salt)

    pids = list_weixin_pids()
    if not pids:
        raise RuntimeError("Weixin.exe 没有运行 —— 密钥只在微信运行期间存在于内存，请先登录微信")
    log(f"[wechat] 待扫描进程: {', '.join(str(p) for p in pids)}")

    key_by_salt: dict[str, str] = {}
    for pid in pids:
        if not missing:
            break
        h = _open_process(pid)
        if not h:
            log(f"[wechat] PID={pid} 打不开，跳过")
            continue
        try:
            regions = _regions(h)
            log(f"[wechat] PID={pid}: {len(regions)} 个可读区域")
            needles = _find_needles(h, regions)
            log(f"[wechat] PID={pid}: Config.Cipher 锚点 {len(needles)} 个")

            candidates: list[bytes] = []
            if needles:
                blobs = _blobs_from_config_objects(h, regions, needles)
                log(f"[wechat] PID={pid}: 配置 blob {len(blobs)} 个")
                candidates = _candidate_keys(blobs)
            if not key_by_salt:
                candidates += _legacy_candidate_keys(h, regions)
            candidates = list({k: None for k in candidates})
            log(f"[wechat] PID={pid}: 候选 key {len(candidates)} 个")

            for key in candidates:
                for salt_hex in list(missing):
                    for db in by_salt[salt_hex]:
                        if page1_hmac_ok(key, db["page1"]):
                            key_by_salt[salt_hex] = key.hex()
                            missing.discard(salt_hex)
                            log(f"  [KEY] salt={salt_hex} -> {', '.join(d['rel'] for d in by_salt[salt_hex])}")
                            break
        finally:
            _kernel32.CloseHandle(h)

    if not key_by_salt:
        version = detect_weixin_version() or "未知"
        raise RuntimeError(
            f"没扫到任何可用密钥（检测到微信版本 {version}；已验证可用："
            f"{'、'.join(VERIFIED_VERSIONS)}）。可能原因：微信版本变了导致对象偏移/"
            "XOR mask 失效，或微信刚重启还没打开这些库。改 keyscan.py 顶部的偏移常量"
            "后重试，或在该版本上重新跟一遍 com.Tencent.WCDB.Config.Cipher 对象。"
        )

    result: dict[str, dict] = {}
    for d in databases:
        key_hex = key_by_salt.get(d["salt"].hex())
        if not key_hex:
            continue
        result[d["rel"]] = {
            "enc_key": key_hex,
            "salt": d["salt"].hex(),
            "size_mb": round(d["size"] / 1048576, 1),
        }

    unmatched = [d["rel"] for d in databases if d["rel"] not in result]
    log(f"[wechat] 匹配 {len(result)}/{len(databases)} 个库")
    if unmatched:
        log("[wechat] 未覆盖（通常是空库或未加密库）: " + ", ".join(unmatched[:8]))
    return result
