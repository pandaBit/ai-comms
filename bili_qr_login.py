#!/usr/bin/env python3
"""B 站官方网页扫码登录助手（纯标准库 + macOS 原生 CoreImage 生成二维码）。

安全边界：
- 仅调用 B 站官方公开网页扫码接口（passport.bilibili.com）。
- 扫码得到的 Cookie 仅原子写入本机 .secrets.json（0600 权限）的 bili_cookie 字段，
  绝不打印到标准输出、日志或状态文件中。
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent
SECRETS_PATH = ROOT_DIR / ".secrets.json"
DEFAULT_QR_PATH = ROOT_DIR / "output" / "bili_login_qr.png"
DEFAULT_STATUS_PATH = ROOT_DIR / "output" / "bili_qr_status.json"

PASSPORT_GENERATE = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
PASSPORT_POLL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"

BILI_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

_SWIFT_QR_SCRIPT = r"""
import Foundation
import CoreImage
import ImageIO
import UniformTypeIdentifiers

let args = CommandLine.arguments
guard args.count >= 3 else {
    fputs("usage: qr <text> <out_png>\n", stderr)
    exit(2)
}
let text = args[1]
let outPath = args[2]

guard let filter = CIFilter(name: "CIQRCodeGenerator") else {
    fputs("CIQRCodeGenerator unavailable\n", stderr)
    exit(3)
}
filter.setValue(text.data(using: .utf8), forKey: "inputMessage")
filter.setValue("M", forKey: "inputCorrectionLevel")
guard let raw = filter.outputImage else {
    fputs("empty QR outputImage\n", stderr)
    exit(4)
}
let scaled = raw.transformed(by: CGAffineTransform(scaleX: 12, y: 12))
let extent = scaled.extent
let pad: CGFloat = 48
let canvasRect = CGRect(
    x: extent.minX - pad,
    y: extent.minY - pad,
    width: extent.width + pad * 2,
    height: extent.height + pad * 2
)
let bg = CIImage(color: .white).cropped(to: canvasRect)
let composed = scaled.composited(over: bg)
let ctx = CIContext(options: [.useSoftwareRenderer: true])
guard let cg = ctx.createCGImage(composed, from: composed.extent) else {
    fputs("createCGImage failed\n", stderr)
    exit(5)
}
let outURL = URL(fileURLWithPath: outPath)
guard let dest = CGImageDestinationCreateWithURL(
    outURL as CFURL,
    UTType.png.identifier as CFString,
    1,
    nil
) else {
    fputs("CGImageDestinationCreateWithURL failed\n", stderr)
    exit(6)
}
CGImageDestinationAddImage(dest, cg, nil)
guard CGImageDestinationFinalize(dest) else {
    fputs("CGImageDestinationFinalize failed\n", stderr)
    exit(7)
}
"""


def _write_json_atomic(path: Path, data: Dict[str, Any], mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode if mode is not None else 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(str(tmp), mode)
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _update_status(status_path: Path, **fields: Any) -> None:
    payload = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        **fields,
    }
    _write_json_atomic(status_path, payload, mode=0o644)


def render_qr_png(content: str, out_path: Path) -> Path:
    """使用 macOS 原生 CoreImage 生成带白边的二维码 PNG（零第三方依赖）。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["/usr/bin/swift", "-", content, str(out_path)],
        input=_SWIFT_QR_SCRIPT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        raise RuntimeError(f"生成二维码图片失败 (rc={proc.returncode}): {(proc.stderr or '')[:240]}")
    return out_path


def _http_get_json(opener: urllib.request.OpenerDirector, url: str, timeout: int = 12) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": BILI_UA,
            "Referer": "https://www.bilibili.com/",
            "Accept": "application/json, text/plain, */*",
        },
        method="GET",
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(2 * 1024 * 1024)
    obj = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(obj, dict):
        raise RuntimeError("B 站接口返回非 JSON 对象")
    return obj


def _extract_cookies(jar: http.cookiejar.CookieJar, callback_url: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for c in jar:
        if c.name and c.value:
            cookies[c.name] = c.value
    if callback_url:
        parsed = urllib.parse.urlsplit(callback_url)
        qs = urllib.parse.parse_qs(parsed.query)
        for key in ("DedeUserID", "DedeUserID__ckMd5", "SESSDATA", "bili_jct"):
            vals = qs.get(key)
            if vals and vals[0] and key not in cookies:
                cookies[key] = vals[0]
    return cookies


def save_bili_cookie(cookie_str: str, secrets_path: Path = SECRETS_PATH) -> None:
    """只更新 .secrets.json 的 bili_cookie 字段，保留其他所有密钥且强制 0600 权限。"""
    existing: Dict[str, Any] = {}
    if secrets_path.is_file():
        try:
            loaded = json.loads(secrets_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing["bili_cookie"] = cookie_str
    _write_json_atomic(secrets_path, existing, mode=0o600)


def verify_login(cookie_str: str) -> Tuple[bool, str]:
    """用刚拿到的 Cookie 调 /x/web-interface/nav 验证登录态（不暴露 Cookie）。"""
    req = urllib.request.Request(
        NAV_URL,
        headers={
            "User-Agent": BILI_UA,
            "Referer": "https://www.bilibili.com/",
            "Cookie": cookie_str,
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            obj = json.loads(resp.read(1024 * 1024).decode("utf-8", errors="replace"))
        data = obj.get("data") if isinstance(obj, dict) else None
        if isinstance(data, dict) and data.get("isLogin"):
            return True, str(data.get("uname") or "")
    except Exception:
        pass
    return False, ""


def run_qr_login(
    qr_path: Path = DEFAULT_QR_PATH,
    status_path: Path = DEFAULT_STATUS_PATH,
    secrets_path: Path = SECRETS_PATH,
    timeout_sec: int = 105,
    poll_interval: float = 2.0,
    open_preview: bool = True,
) -> Dict[str, Any]:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    _update_status(status_path, status="generating", message="正在向 B 站申请登录二维码...")
    gen = _http_get_json(opener, PASSPORT_GENERATE)
    if gen.get("code") != 0 or not isinstance(gen.get("data"), dict):
        msg = f"申请二维码失败: code={gen.get('code')} msg={gen.get('message', '')}"
        _update_status(status_path, status="error", message=msg)
        return {"ok": False, "status": "error", "message": msg}

    qr_url = str(gen["data"].get("url") or "").strip()
    qr_key = str(gen["data"].get("qrcode_key") or "").strip()
    if not qr_url or not qr_key:
        msg = "B 站返回数据缺少 url 或 qrcode_key"
        _update_status(status_path, status="error", message=msg)
        return {"ok": False, "status": "error", "message": msg}

    render_qr_png(qr_url, qr_path)
    if open_preview:
        subprocess.run(["/usr/bin/open", str(qr_path)], check=False)

    _update_status(
        status_path,
        status="waiting_scan",
        qr_path=str(qr_path),
        message="二维码已弹出，请打开手机 B 站 App 扫一扫并确认登录",
    )

    deadline = time.monotonic() + max(15, int(timeout_sec))
    last_code = None
    while time.monotonic() < deadline:
        poll_url = PASSPORT_POLL + "?" + urllib.parse.urlencode({"qrcode_key": qr_key})
        try:
            res = _http_get_json(opener, poll_url)
        except Exception as exc:
            time.sleep(poll_interval)
            continue

        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        code = data.get("code")
        if code != last_code:
            last_code = code
            if code == 86090:
                _update_status(
                    status_path,
                    status="scanned_waiting_confirm",
                    qr_path=str(qr_path),
                    message="已扫码，请在手机 B 站上点击「确认登录」",
                )
        if code == 0:
            callback_url = str(data.get("url") or "")
            cookies = _extract_cookies(jar, callback_url)
            if not cookies.get("SESSDATA"):
                msg = "扫码返回成功但未提取到 SESSDATA"
                _update_status(status_path, status="error", message=msg)
                return {"ok": False, "status": "error", "message": msg}
            cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
            save_bili_cookie(cookie_str, secrets_path=secrets_path)
            is_login, uname = verify_login(cookie_str)
            try:
                if qr_path.is_file():
                    qr_path.unlink()
            except OSError:
                pass
            result = {
                "ok": True,
                "status": "succeeded",
                "is_login": is_login,
                "uname": uname,
                "cookie_keys": sorted(cookies.keys()),
                "secrets_path": str(secrets_path),
                "message": f"登录成功，已安全写入 .secrets.json（账号：{uname or '已登录'}）",
            }
            _update_status(status_path, **result)
            return result

        if code == 86038:
            msg = "二维码已过期，请重新生成"
            _update_status(status_path, status="expired", message=msg)
            return {"ok": False, "status": "expired", "message": msg}

        time.sleep(poll_interval)

    msg = f"等待扫码超时（{timeout_sec}秒内未确认登录）"
    _update_status(status_path, status="timeout", qr_path=str(qr_path), message=msg)
    return {"ok": False, "status": "timeout", "message": msg}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="B 站官方网页扫码登录助手")
    ap.add_argument("--qr-path", default=str(DEFAULT_QR_PATH))
    ap.add_argument("--status-path", default=str(DEFAULT_STATUS_PATH))
    ap.add_argument("--timeout", type=int, default=105)
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--selftest-qr", default="", help="仅离线自测二维码生成，不联网")
    args = ap.parse_args(argv)

    if args.selftest_qr:
        out = render_qr_png(args.selftest_qr, Path(args.qr_path))
        print(json.dumps({"ok": True, "qr_path": str(out), "bytes": out.stat().st_size}, ensure_ascii=False))
        return 0

    result = run_qr_login(
        qr_path=Path(args.qr_path),
        status_path=Path(args.status_path),
        timeout_sec=args.timeout,
        open_preview=not args.no_open,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
