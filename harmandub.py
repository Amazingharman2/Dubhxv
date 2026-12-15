#!/usr/bin/env python3
"""
Harmandub — AI Video Dubbing Studio
Auto-installs dependencies & FFmpeg. Works on Render / Railway / local.

Usage:
    python3 harmandub.py                        # Web studio on 0.0.0.0:$PORT (or 8910)
    python3 harmandub.py --port 8910            # Custom port
    python3 harmandub.py --dub in.mp4 --to english -o out.mp4
"""

# ────────────────────────────────────────────────────────────────────────────
# 1) BOOTSTRAP — auto-install missing Python packages BEFORE importing them
# ────────────────────────────────────────────────────────────────────────────
import importlib
import os
import subprocess
import sys


def _bootstrap():
    required = [
        ("requests", "requests"),
        ("static_ffmpeg", "static-ffmpeg"),
    ]
    for mod, pkg in required:
        try:
            importlib.import_module(mod)
        except ImportError:
            print(f"[setup] Installing {pkg} …", flush=True)
            try:
                subprocess.check_call(
                    [sys.executable, "-m", "pip", "install", "--quiet", "--no-input", pkg]
                )
            except Exception as exc:
                print(f"[setup] Could not install {pkg}: {exc}", flush=True)


_bootstrap()

# ────────────────────────────────────────────────────────────────────────────
# 2) STANDARD IMPORTS (safe now)
# ────────────────────────────────────────────────────────────────────────────
import argparse
import base64
import html
import json
import math
import mimetypes
import re
import secrets
import shutil
import signal
import tempfile
import threading
import time
import traceback
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import requests

# ────────────────────────────────────────────────────────────────────────────
# 3) FFMPEG AUTO-INSTALL (cross platform — bundled binary if missing)
# ────────────────────────────────────────────────────────────────────────────
def _ensure_ffmpeg() -> bool:
    """Guarantee ffmpeg + ffprobe are on PATH. Installs via static-ffmpeg if needed."""
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return True
    # Debian/Ubuntu fallback (Render containers)
    if shutil.which("apt-get"):
        try:
            subprocess.run(["apt-get", "update", "-qq"], check=False, timeout=120,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["apt-get", "install", "-y", "-qq", "ffmpeg"], check=False,
                           timeout=300, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if shutil.which("ffmpeg") and shutil.which("ffprobe"):
                print("[setup] FFmpeg installed via apt-get", flush=True)
                return True
        except Exception:
            pass
    # Bundled binary via static-ffmpeg
    try:
        from static_ffmpeg import run as _sf
        ff, fp = _sf.get_or_fetch_platform_executables_else_raise()
        bin_dir = Path(ff).parent
        for name, target in (("ffmpeg", ff), ("ffprobe", fp)):
            link = bin_dir / name
            try:
                if link.exists() or link.is_symlink():
                    if not link.exists():
                        link.symlink_to(target)
                else:
                    link.symlink_to(target)
            except OSError:
                pass
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
        ok = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
        print(f"[setup] FFmpeg ready (bundled): {ok}", flush=True)
        return ok
    except Exception as exc:
        print(f"[setup] FFmpeg auto-install failed: {exc}", flush=True)
        return False


FFMPEG_OK = _ensure_ffmpeg()

# ────────────────────────────────────────────────────────────────────────────
# 4) PATHS  (writable on Render / Railway / local)
# ────────────────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent
WORK_ROOT = Path(os.environ.get("HARMANDUB_WORK_DIR") or (ROOT / "harmandub_work"))
UPLOAD_DIR = WORK_ROOT / "uploads"
OUTPUT_DIR = WORK_ROOT / "outputs"
STATIC_DIR = ROOT / "static"
for _d in (WORK_ROOT, UPLOAD_DIR, OUTPUT_DIR, STATIC_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

# ────────────────────────────────────────────────────────────────────────────
# 5) BACKEND CONFIG  (obfuscated via base64 — never shown in UI/logs)
# ────────────────────────────────────────────────────────────────────────────
def _d(s: str) -> str:
    return base64.b64decode(s.encode()).decode()


_AUTH_KEY = "AIzaSyCM3w7SKmg25eRBgh4tmjPpXDWED-iFp9Q"
_DB_URL = _d("aHR0cHM6Ly9tYWVzdHJvLTIxODkyMC5maXJlYmFzZWlvLmNvbQ==")
_UPLOAD_URL = _d("aHR0cHM6Ly91cGxvYWRlci5tYWVzdHJhc3VpdGUuY29t")
_SERVER_URL = _d("aHR0cHM6Ly9zZXJ2ZXIubWFlc3RyYS5haQ==")
_ORIGIN = _d("aHR0cHM6Ly9tYWVzdHJhLmFp")
_COMMON_HEADERS = {
    "Origin": _ORIGIN,
    "Referer": _ORIGIN + "/",
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
    ),
}
_CODE_ALPHABET = "57X6y3wQZNzYjJB2L_10pxbackgroundhimselfUTF-8DEMOGRAPHICSVqvt4KW9"
_PUSH_CHARS = "-0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz"

# ────────────────────────────────────────────────────────────────────────────
# 6) LANGUAGES
# ────────────────────────────────────────────────────────────────────────────
SOURCE_LANGUAGES: list[tuple[str, str]] = [
    ("af-ZA", "Afrikaans"), ("am-ET", "Amharic"), ("ar-SA", "Arabic"),
    ("hy-AM", "Armenian"), ("az-AZ", "Azerbaijani"), ("eu-ES", "Basque"),
    ("bn-IN", "Bengali"), ("bs", "Bosnian"), ("bg-BG", "Bulgarian"),
    ("my-MM", "Burmese"), ("yue-HK", "Cantonese"), ("ca-ES", "Catalan"),
    ("zh-CN", "Chinese Mandarin"), ("zh-TW", "Chinese Traditional"),
    ("hr-HR", "Croatian"), ("cs-CZ", "Czech"), ("da-DK", "Danish"),
    ("nl-BE", "Dutch"), ("en-US", "English"), ("et-EE", "Estonian"),
    ("fil-PH", "Filipino"), ("fi-FI", "Finnish"), ("fr-FR", "French"),
    ("gl-ES", "Galician"), ("ka-GE", "Georgian"), ("de-DE", "German"),
    ("el-GR", "Greek"), ("gu-IN", "Gujarati"), ("he-IL", "Hebrew"),
    ("hi-IN", "Hindi"), ("hu-HU", "Hungarian"), ("is-IS", "Icelandic"),
    ("id-ID", "Indonesian"), ("ga-IE", "Irish"), ("it-IT", "Italian"),
    ("ja-JP", "Japanese"), ("jv-ID", "Javanese"), ("kn-IN", "Kannada"),
    ("km-KH", "Khmer"), ("ko-KR", "Korean"), ("lo-LA", "Lao"),
    ("lv-LV", "Latvian"), ("lt-LT", "Lithuanian"), ("mk-MK", "Macedonian"),
    ("ms-MY", "Malay"), ("ml-IN", "Malayalam"), ("mt-MT", "Maltese"),
    ("mr-IN", "Marathi"), ("ne-NP", "Nepali"), ("nb-NO", "Norwegian"),
    ("fa-IR", "Persian"), ("pl-PL", "Polish"), ("pt-PT", "Portuguese"),
    ("ro-RO", "Romanian"), ("ru-RU", "Russian"), ("sr-RS", "Serbian"),
    ("si-LK", "Sinhala"), ("sk-SK", "Slovak"), ("sl-SI", "Slovenian"),
    ("es-ES", "Spanish"), ("su-ID", "Sundanese"), ("sw-KE", "Swahili"),
    ("sv-SE", "Swedish"), ("ta-MY", "Tamil"), ("te-IN", "Telugu"),
    ("th-TH", "Thai"), ("tr-TR", "Turkish"), ("uk-UA", "Ukrainian"),
    ("ur-IN", "Urdu"), ("uz-UZ", "Uzbek"), ("vi-VN", "Vietnamese"),
    ("zu-ZA", "Zulu"),
]
TARGET_LANGUAGES = [(n.lower(), n) for _, n in SOURCE_LANGUAGES]
SOURCE_CODE_SET = {c for c, _ in SOURCE_LANGUAGES}
TARGET_CODE_SET = {c for c, _ in TARGET_LANGUAGES}
SOURCE_NAME_MAP = {c: n for c, n in SOURCE_LANGUAGES}
TARGET_NAME_MAP = {c: n for c, n in TARGET_LANGUAGES}

_VOICEOVER_LOCK = threading.Lock()


class DubError(RuntimeError):
    """Raised when any dubbing step fails."""


# ────────────────────────────────────────────────────────────────────────────
# 7) HELPERS
# ────────────────────────────────────────────────────────────────────────────
def _gen_code(length: int = 21) -> str:
    return "".join(_CODE_ALPHABET[b & 63] for b in os.urandom(length))


def _gen_push_id() -> str:
    now = int(time.time() * 1000)
    tc = []
    for _ in range(8):
        tc.append(_PUSH_CHARS[now % 64])
        now //= 64
    suffix = "".join(_PUSH_CHARS[b & 63] for b in os.urandom(12))
    return "".join(reversed(tc)) + suffix


def _safe_filename(name: str, fallback: str = "video.mp4") -> str:
    base = Path(name or fallback).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    return cleaned or fallback


def probe_media(path: Path) -> dict[str, Any]:
    if not shutil.which("ffprobe"):
        return {"duration": None, "width": None, "height": None, "has_audio": True}
    cmd = [
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,width,height",
        "-of", "json", str(path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except Exception:
        return {"duration": None, "width": None, "height": None, "has_audio": True}
    if res.returncode != 0:
        return {"duration": None, "width": None, "height": None, "has_audio": True}
    try:
        data = json.loads(res.stdout or "{}")
    except Exception:
        data = {}
    dur = None
    try:
        dur = float(data.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        dur = None
    w = h = None
    has_audio = False
    for st in data.get("streams", []):
        if st.get("codec_type") == "video" and w is None:
            w, h = st.get("width"), st.get("height")
        elif st.get("codec_type") == "audio":
            has_audio = True
    return {"duration": dur, "width": w, "height": h, "has_audio": has_audio}


def vtt_to_srt(vtt_text: str) -> str:
    blocks = re.split(r"\r?\n\r?\n+", vtt_text.strip())
    out, idx = [], 1
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if ts_idx == -1:
            continue
        parts = [p.strip().split()[0] for p in lines[ts_idx].split("-->", 1)]
        if len(parts) != 2:
            continue

        def _norm(ts: str) -> str:
            ts = ts.replace(",", ".")
            segs = ts.split(":")
            if len(segs) == 2:
                segs = ["00", segs[0], segs[1]]
            hh, mm, ss = segs[0].zfill(2), segs[1].zfill(2), segs[2]
            if "." in ss:
                sw, ms = ss.split(".", 1)
                ms = (ms + "000")[:3]
            else:
                sw, ms = ss, "000"
            return f"{hh}:{mm}:{sw.zfill(2)},{ms}"

        text = "\n".join(lines[ts_idx + 1 :]).strip()
        if text:
            out.append(f"{idx}\n{_norm(parts[0])} --> {_norm(parts[1])}\n{text}")
            idx += 1
    return "\n\n".join(out) + ("\n" if out else "")


def parse_vtt_cues(vtt_text: str) -> list[dict[str, Any]]:
    def _to_sec(ts: str) -> float:
        val = 0.0
        for p in ts.strip().replace(",", ".").split(":"):
            val = val * 60.0 + float(p or 0.0)
        return val

    cues = []
    for block in re.split(r"\r?\n\r?\n+", (vtt_text or "").strip()):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        ts_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if ts_idx == -1:
            continue
        a, b = [p.strip().split()[0] for p in lines[ts_idx].split("-->", 1)]
        text = " ".join(lines[ts_idx + 1 :]).strip()
        if text:
            cues.append({"start": _to_sec(a), "end": _to_sec(b),
                         "label": a.split(".")[0], "text": text})
    return cues


# ────────────────────────────────────────────────────────────────────────────
# 8) OPTIONS & DUB CLIENT
# ────────────────────────────────────────────────────────────────────────────
@dataclass
class DubOptions:
    source_lang: str = "en-US"
    target_lang: str = "spanish"
    translate_enabled: bool = True
    speaker_count: str = "auto"
    multiple_speaker: bool = True
    audio_description: bool = False
    mix_mode: str = "replace"
    dub_volume: float = 1.0
    orig_volume: float = 0.22
    burn_subtitles: bool = False
    clip_start: float | None = None
    clip_end: float | None = None
    chunk_long: bool = True
    part_duration: int = 60
    max_threads: int = 2


class DubClient:
    """Cloud dubbing client (endpoints hidden from logs & UI)."""

    def __init__(self, log: Callable[[str], None] | None = None) -> None:
        self.sess = requests.Session()
        self.sess.headers.update(_COMMON_HEADERS)
        self.log = log or (lambda _m: None)
        self.uid = ""
        self.id_token = ""

    def sign_in(self) -> tuple[str, str]:
        url = f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={_AUTH_KEY}"
        r = self.sess.post(url, json={"returnSecureToken": True}, timeout=25)
        if not r.ok:
            raise DubError(f"Session init failed ({r.status_code})")
        data = r.json()
        self.uid = data["localId"]
        self.id_token = data["idToken"]
        self.log(f"Session ready ({self.uid[:8]}…)")
        return self.uid, self.id_token

    def _post_retry(self, url: str, *, label: str, attempts: int = 5, **kw: Any) -> requests.Response:
        last = None
        for attempt in range(attempts):
            if attempt:
                wait = min(24.0, 2.0 * (2 ** (attempt - 1)))
                self.log(f"{label}: retrying in {wait:.0f}s…")
                time.sleep(wait)
            last = self.sess.post(url, **kw)
            if last.status_code != 429 and last.status_code < 500:
                return last
        if last is None:
            raise DubError(f"{label} failed before sending")
        return last

    def upload_multipart(self, file_path: Path, mime_type: str,
                         on_progress: Callable[[float], None] | None = None) -> dict[str, Any]:
        if not self.id_token:
            self.sign_in()
        code = _gen_code(21)
        ext = file_path.suffix.lstrip(".") or "mp4"
        upload_code = f"{code}.{ext}"
        file_size = file_path.stat().st_size

        r = self.sess.post(
            f"{_UPLOAD_URL}/s3/multipart",
            json={
                "filename": file_path.name, "type": mime_type,
                "metadata": {"code": code, "uploadCode": upload_code, "idToken": self.id_token},
            }, timeout=30,
        )
        if not r.ok:
            raise DubError(f"Upload init failed ({r.status_code})")
        mp = r.json()
        key, upload_id = mp["key"], mp["uploadId"]

        chunk_size = 5 * 1024 * 1024
        total = max(1, (file_size + chunk_size - 1) // chunk_size)
        part_nums = ",".join(str(i) for i in range(1, total + 1))

        r = self.sess.get(
            f"{_UPLOAD_URL}/s3/multipart/{urllib.parse.quote(upload_id, safe='')}/batch",
            params={"key": key, "partNumbers": part_nums}, timeout=30,
        )
        if not r.ok:
            raise DubError(f"Presign failed ({r.status_code})")
        presigned = r.json()["presignedUrls"]

        parts, uploaded = [], 0
        with file_path.open("rb") as fh:
            for idx in range(1, total + 1):
                chunk = fh.read(chunk_size)
                ur = requests.put(presigned[str(idx)], data=chunk, timeout=180)
                if not ur.ok:
                    raise DubError(f"Chunk {idx}/{total} failed ({ur.status_code})")
                parts.append({"PartNumber": idx, "ETag": ur.headers.get("ETag", "")})
                uploaded += len(chunk)
                if on_progress:
                    on_progress(min(1.0, uploaded / max(1, file_size)))
                self.log(f"Upload chunk {idx}/{total}")

        cr = self.sess.post(
            f"{_UPLOAD_URL}/s3/multipart/{urllib.parse.quote(upload_id, safe='')}/complete",
            params={"key": key}, json={"parts": parts}, timeout=30,
        )
        if not cr.ok:
            raise DubError(f"Upload finalize failed ({cr.status_code})")
        return {"code": code, "upload_code": upload_code, "file_name": file_path.name,
                "file_size": file_size, "file_type": mime_type, "file_key": _gen_push_id()}

    def start_transcribe(self, u: dict[str, Any], opts: DubOptions) -> None:
        cfg: dict[str, Any] = {
            "speakerCount": opts.speaker_count or "auto",
            "languageCode": opts.source_lang,
            "multipleSpeaker": bool(opts.multiple_speaker),
            "willUploadSubtitle": False,
            "isAudioDescriptionEnabled": bool(opts.audio_description),
        }
        if opts.translate_enabled and opts.target_lang:
            cfg["targetLanguageCode"] = opts.target_lang
        payload = {
            "folderName": "root", "configuration": cfg, "convertType": "voiceovers",
            "file": {
                "name": u["file_name"], "size": u["file_size"], "type": u["file_type"],
                "key": u["file_key"], "code": u["upload_code"], "fileId": u["code"],
                "speakerCount": opts.speaker_count or "auto",
                "meta": {"code": u["code"], "uploadCode": u["upload_code"]},
            },
            "isTrialFile": True, "fileExists": False, "refKey": u["file_key"],
            "requesterUid": self.uid, "idToken": self.id_token,
        }
        r = self._post_retry(
            f"{_SERVER_URL}/api/webTranscribe", label="Transcription",
            data=json.dumps(payload), headers={"Content-Type": "text/plain"}, timeout=45,
        )
        if not r.ok:
            raise DubError(f"Transcription rejected ({r.status_code})")
        self.log("Transcription job queued")

    def poll_transcribe(self, file_key: str,
                        on_status: Callable[[str, float], None] | None = None,
                        timeout_sec: int = 360) -> dict[str, Any]:
        deadline = time.time() + timeout_sec
        last = ""
        while time.time() < deadline:
            r = self.sess.get(
                f"{_DB_URL}/voiceovers/{self.uid}/{file_key}.json",
                params={"auth": self.id_token}, timeout=20,
            )
            val = r.json() if r.ok else None
            if isinstance(val, dict):
                st = str(val.get("status") or "")
                if st and st != last:
                    last = st
                    self.log(f"Status: {st}")
                m = re.match(r"^(\d+)\s*%$", st)
                pct = min(0.92, int(m.group(1)) / 100.0) if m else 0.15
                if on_status:
                    on_status(st or "processing", pct)
                if st == "done" and (val.get("mediaCode") or not val.get("isVideo")):
                    return val
                if st in ("error", "failed"):
                    raise DubError("Cloud processing failed")
                if st == "uploaded_server":
                    raise DubError("Trial quota reached for this session")
            time.sleep(2.2)
        raise DubError("Transcription timed out")

    def generate_voiceover(self, file_key: str, lang: str, timeout_sec: int = 180) -> str:
        lang = lang.lower()
        with _VOICEOVER_LOCK:
            r = self._post_retry(
                f"{_SERVER_URL}/api/generateVoiceover", label=f"Voiceover ({lang})", attempts=6,
                data=json.dumps({"idToken": self.id_token, "requesterUid": self.uid,
                                 "voiceoverId": file_key, "selectedLanguage": lang}),
                headers={"Content-Type": "text/plain"}, timeout=45,
            )
            if r.ok:
                time.sleep(0.8)
        if not r.ok:
            raise DubError(f"Voiceover synthesis failed ({r.status_code})")
        self.log(f"Synthesizing voiceover in {lang}…")
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            sr = self.sess.get(
                f"{_DB_URL}/voiceovers/{self.uid}/{file_key}/synthesizeStatus.json",
                params={"auth": self.id_token}, timeout=20,
            )
            val = sr.json() if sr.ok else None
            if isinstance(val, dict):
                matched = next((k for k in val if k.lower() == lang), None)
                if matched:
                    st = val[matched]
                    if st == "done":
                        self.log("Voiceover synthesis complete")
                        return matched
                    if st is False:
                        raise DubError("Voiceover synthesis failed")
            time.sleep(2.0)
        raise DubError("Voiceover synthesis timed out")

    def fetch_outputs(self, file_key: str, done_obj: dict[str, Any],
                      synth_lang: str, src_lang: str) -> dict[str, Any]:
        vo = self._post_retry(
            f"{_SERVER_URL}/api/getVoiceoverViewUrl", label="Voiceover URL", attempts=5,
            data=json.dumps({"idToken": self.id_token, "voiceoverId": file_key,
                             "selectedLanguage": synth_lang}),
            headers={"Content-Type": "text/plain"}, timeout=30,
        )
        vo_url = vo.json().get("url") if vo.ok else None
        if not vo_url:
            raise DubError(f"Voiceover URL unavailable ({vo.status_code})")

        media_url = None
        if done_obj.get("mediaCode"):
            mr = self._post_retry(
                f"{_SERVER_URL}/api/getMediaUrl", label="Media URL", attempts=4,
                data=json.dumps({"idToken": self.id_token, "convertType": "voiceovers",
                                 "refKey": file_key, "mediaCode": done_obj.get("mediaCode"),
                                 "isVideo": bool(done_obj.get("isVideo")), "isNotOwner": False}),
                headers={"Content-Type": "text/plain"}, timeout=30,
            )
            if mr.ok:
                mj = mr.json()
                if isinstance(mj, list) and mj:
                    media_url = mj[0]

        def _vtt(lang: str | None) -> str:
            body: dict[str, Any] = {"idToken": self.id_token, "refKey": file_key,
                                    "convertType": "voiceovers", "format": "vtt"}
            if lang:
                body["language"] = lang
            sr = self._post_retry(
                f"{_SERVER_URL}/api/exportSubtitle", label="Subtitle export", attempts=4,
                data=json.dumps(body), headers={"Content-Type": "text/plain"}, timeout=25,
            )
            return sr.text if sr.ok else ""

        return {"voiceover_url": vo_url, "media_url": media_url,
                "translated_vtt": _vtt(synth_lang), "original_vtt": _vtt(src_lang)}


# ────────────────────────────────────────────────────────────────────────────
# 9) FFMPEG HELPERS
# ────────────────────────────────────────────────────────────────────────────
def prepare_clip(src: Path, dest: Path, start: float | None, end: float | None) -> Path:
    if start is None and end is None:
        return src
    if not shutil.which("ffmpeg"):
        raise DubError("ffmpeg unavailable for trimming")
    cmd = ["ffmpeg", "-y"]
    if start and start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if end and end > (start or 0):
        cmd += ["-t", f"{(end - (start or 0.0)):.3f}"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dest)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    if res.returncode != 0:
        raise DubError(f"Trim failed: {res.stderr[-200:]}")
    return dest


def mux_dubbed(video: Path, dub: Path, out_mp4: Path, opts: DubOptions, srt: Path | None = None) -> None:
    if not shutil.which("ffmpeg"):
        raise DubError("ffmpeg unavailable")
    v_info = probe_media(video)
    a_info = probe_media(dub)
    v_dur = v_info.get("duration") or 0.0
    a_dur = a_info.get("duration") or 0.0
    target = v_dur if v_dur > 0 else a_dur
    if a_dur > 0 and v_dur > a_dur + 3.0:
        target = min(v_dur, max(a_dur + 0.5, 60.0))
    has_orig = bool(v_info.get("has_audio"))
    dub_vol = max(0.1, min(2.5, float(opts.dub_volume)))
    orig_vol = max(0.0, min(1.0, float(opts.orig_volume)))

    cmd = ["ffmpeg", "-y", "-i", str(video), "-i", str(dub)]
    filters = []
    if opts.burn_subtitles and srt and srt.exists() and srt.stat().st_size > 0:
        esc = str(srt).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        filters.append(f"[0:v]subtitles='{esc}':force_style='FontSize=18,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,MarginV=24'[vout]")
        v_map, v_codec = "[vout]", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    else:
        v_map, v_codec = "0:v:0", ["-c:v", "copy"]

    if opts.mix_mode == "blend" and has_orig:
        filters.append(f"[0:a]volume={orig_vol:.2f}[origa];[1:a]volume={dub_vol:.2f},apad[duba];[origa][duba]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]")
        audio_maps = ["-map", "[aout]"]
    elif opts.mix_mode == "dual" and has_orig:
        filters.append(f"[1:a]volume={dub_vol:.2f},apad[duba]")
        audio_maps = ["-map", "[duba]", "-map", "0:a:0"]
    else:
        filters.append(f"[1:a]volume={dub_vol:.2f},apad[aout]")
        audio_maps = ["-map", "[aout]"]

    if filters:
        cmd += ["-filter_complex", ";".join(filters)]
    cmd += ["-map", v_map] + audio_maps + v_codec + [
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
    ]
    cmd += ["-t", f"{target:.3f}"] if target > 0 else ["-shortest"]
    cmd.append(str(out_mp4))
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if res.returncode != 0:
        raise DubError(f"Mux failed: {res.stderr[-300:]}")


def _audio_to_video(audio: Path, out: Path) -> None:
    res = subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0x0b0d16:s=1280x720:r=30",
         "-i", str(audio), "-shortest", "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "22", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, timeout=600,
    )
    if res.returncode != 0:
        raise DubError(f"Audio→video failed: {res.stderr[-300:]}")


# ────────────────────────────────────────────────────────────────────────────
# 10) PIPELINES
# ────────────────────────────────────────────────────────────────────────────
def _run_single(input_path: Path, opts: DubOptions, job_dir: Path,
                on_prog: Callable[[str, float, str], None] | None = None,
                logger: Callable[[str], None] | None = None) -> dict[str, Any]:
    job_dir.mkdir(parents=True, exist_ok=True)
    log = logger or (lambda _m: None)
    prog = on_prog or (lambda _s, _p, _m: None)

    prog("prepare", 0.04, "Inspecting media…")
    src_info = probe_media(input_path)
    clipped = prepare_clip(input_path, job_dir / "clipped.mp4", opts.clip_start, opts.clip_end)
    clip_info = probe_media(clipped) if clipped != input_path else src_info

    mime = mimetypes.guess_type(clipped.name)[0] or "video/mp4"
    client = DubClient(log=log)

    prog("auth", 0.08, "Connecting…")
    client.sign_in()

    prog("upload", 0.12, "Uploading…")
    up = client.upload_multipart(
        clipped, mime_type=mime,
        on_progress=lambda f: prog("upload", 0.12 + f * 0.24, f"Uploading ({int(f*100)}%)…"),
    )

    prog("transcribe", 0.38, "Transcribing & translating…")
    client.start_transcribe(up, opts)
    done = client.poll_transcribe(
        up["file_key"],
        on_status=lambda st, pct: prog("transcribe", 0.40 + pct * 0.28, f"Transcribing: {st}"),
    )

    target_lang = opts.target_lang if opts.translate_enabled else SOURCE_NAME_MAP.get(opts.source_lang, "english").lower()
    actual_target = str(done.get("configuration", {}).get("targetLanguageCode") or target_lang).lower()

    prog("synthesize", 0.70, f"Generating {TARGET_NAME_MAP.get(actual_target, actual_target)} voiceover…")
    synth_lang = client.generate_voiceover(up["file_key"], actual_target)

    prog("download", 0.84, "Downloading audio & subtitles…")
    outs = client.fetch_outputs(up["file_key"], done, synth_lang, opts.source_lang)

    dub_mp3 = job_dir / "dubbed_audio.mp3"
    with requests.get(outs["voiceover_url"], stream=True, timeout=90) as r:
        r.raise_for_status()
        with dub_mp3.open("wb") as fh:
            for chunk in r.iter_content(65536):
                fh.write(chunk)

    trans_vtt = job_dir / "translated.vtt"
    trans_srt = job_dir / "translated.srt"
    orig_vtt = job_dir / "original.vtt"
    orig_srt = job_dir / "original.srt"
    trans_vtt.write_text(outs["translated_vtt"] or "", encoding="utf-8")
    trans_srt.write_text(vtt_to_srt(outs["translated_vtt"] or ""), encoding="utf-8")
    orig_vtt.write_text(outs["original_vtt"] or "", encoding="utf-8")
    orig_srt.write_text(vtt_to_srt(outs["original_vtt"] or ""), encoding="utf-8")

    mux_src = clipped
    if not clip_info.get("width") and outs.get("media_url"):
        tmp_vid = job_dir / "cloud_video.mp4"
        with requests.get(outs["media_url"], stream=True, timeout=90) as mr:
            if mr.ok:
                with tmp_vid.open("wb") as fh:
                    for ch in mr.iter_content(65536):
                        fh.write(ch)
                mux_src = tmp_vid

    prog("mux", 0.90, "Muxing…")
    dubbed = job_dir / "dubbed_video.mp4"
    has_video = bool(probe_media(mux_src).get("width"))
    if has_video:
        mux_dubbed(mux_src, dub_mp3, dubbed, opts, srt=trans_srt)
    else:
        _audio_to_video(dub_mp3, dubbed)

    out_info = probe_media(dubbed)
    dub_info = probe_media(dub_mp3)
    orig_dur = clip_info.get("duration") or done.get("duration") or 0.0
    dub_dur = dub_info.get("duration") or out_info.get("duration") or 0.0
    trimmed = bool(orig_dur and dub_dur and orig_dur > dub_dur + 4.0 and orig_dur > 58.0)

    prog("done", 1.0, "Ready!")
    return {
        "dubbed_video": dubbed, "original_video": mux_src, "dubbed_audio": dub_mp3,
        "translated_vtt": trans_vtt, "translated_srt": trans_srt,
        "original_vtt": orig_vtt, "original_srt": orig_srt,
        "source_lang": opts.source_lang, "source_lang_name": SOURCE_NAME_MAP.get(opts.source_lang, opts.source_lang),
        "target_lang": actual_target, "target_lang_name": TARGET_NAME_MAP.get(actual_target, actual_target.title()),
        "duration": out_info.get("duration") or dub_dur, "original_duration": orig_dur,
        "trimmed_by_trial": trimmed,
        "translated_cues": parse_vtt_cues(outs["translated_vtt"] or ""),
        "original_cues": parse_vtt_cues(outs["original_vtt"] or ""),
        "uid": client.uid, "file_key": up["file_key"],
    }


def _vtt_ts(s: float) -> str:
    s = max(0.0, float(s))
    return f"{int(s//3600):02d}:{int((s%3600)//60):02d}:{s%60:06.3f}"


def _srt_ts(s: float) -> str:
    return _vtt_ts(s).replace(".", ",")


def _offset_cues(cues, off, limit=None):
    out = []
    for c in cues or []:
        st, en = float(c.get("start", 0.0)) + off, float(c.get("end", 0.0)) + off
        if limit is not None:
            en = min(en, limit)
        if en <= st:
            continue
        out.append({"start": st, "end": en, "label": _vtt_ts(st).split(".")[0], "text": c.get("text", "")})
    return out


def _cues_to_vtt(cues):
    lines = ["WEBVTT", ""]
    for c in cues:
        lines += [f"{_vtt_ts(c['start'])} --> {_vtt_ts(c['end'])}", str(c.get("text", "")), ""]
    return "\n".join(lines)


def _cues_to_srt(cues):
    lines = []
    for i, c in enumerate(cues, 1):
        lines += [str(i), f"{_srt_ts(c['start'])} --> {_srt_ts(c['end'])}", str(c.get("text", "")), ""]
    return "\n".join(lines)


def _split_video(src: Path, parts_dir: Path, dur: float, logger=None) -> list[dict[str, Any]]:
    log = logger or (lambda _m: None)
    if not shutil.which("ffmpeg"):
        raise DubError("ffmpeg required for splitting")
    info = probe_media(src)
    total = float(info.get("duration") or 0.0)
    if total <= 0:
        raise DubError("Cannot read video duration")
    has_video = bool(info.get("width"))
    dur = max(8.0, float(dur))
    count = max(1, int(math.ceil((total - 0.02) / dur)))
    parts_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    for i in range(count):
        start = i * dur
        length = min(dur, total - start)
        if length < 0.4:
            continue
        suffix = ".mp4" if has_video else ".m4a"
        out = parts_dir / f"source_{i+1:02d}{suffix}"
        cmd = ["ffmpeg", "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src)]
        if has_video:
            cmd += ["-map", "0:v:0", "-map", "0:a:0?",
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "44100"]
        else:
            cmd += ["-vn", "-c:a", "aac", "-b:a", "192k", "-ar", "44100"]
        cmd += ["-movflags", "+faststart", str(out)]
        log(f"Splitting part {i+1}/{count}")
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=max(300, int(length * 6)))
        if res.returncode != 0:
            raise DubError(f"Split failed: {res.stderr[-200:]}")
        actual = float(probe_media(out).get("duration") or length)
        parts.append({"index": i, "path": out, "start": start, "duration": actual})
    if not parts:
        raise DubError("No parts produced")
    log(f"Created {len(parts)} parts")
    return parts


def _concat_videos(parts: list[Path], out: Path) -> None:
    if not parts:
        raise DubError("No parts to merge")
    list_path = out.with_suffix(".concat.txt")
    lines = [f"file '{str(p).replace(chr(39), chr(39)+chr(92)+chr(39)+chr(39))}'" for p in parts]
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
         "-c", "copy", "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, timeout=600,
    )
    if res.returncode == 0 and probe_media(out).get("width"):
        return
    res = subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", str(out)],
        capture_output=True, text=True, timeout=900,
    )
    if res.returncode != 0:
        raise DubError(f"Merge failed: {res.stderr[-200:]}")


def _concat_audio(parts: list[Path], out: Path) -> None:
    list_path = out.with_suffix(".concat.txt")
    lines = [f"file '{str(p).replace(chr(39), chr(39)+chr(92)+chr(39)+chr(39))}'" for p in parts]
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
         "-c:a", "libmp3lame", "-b:a", "192k", str(out)],
        capture_output=True, text=True, timeout=600,
    )
    if res.returncode != 0:
        raise DubError(f"Audio merge failed: {res.stderr[-200:]}")


def _run_chunked(input_path: Path, opts: DubOptions, job_dir: Path,
                 on_prog=None, logger=None) -> dict[str, Any]:
    job_dir.mkdir(parents=True, exist_ok=True)
    log = logger or (lambda _m: None)
    prog = on_prog or (lambda _s, _p, _m: None)

    prog("prepare", 0.02, "Preparing long video…")
    clipped = prepare_clip(input_path, job_dir / "full_source.mp4", opts.clip_start, opts.clip_end)
    full = probe_media(clipped)
    duration = float(full.get("duration") or 0.0)
    part_dur = max(8, int(opts.part_duration or 60))
    threads = max(1, min(4, int(opts.max_threads or 1)))
    part_count = max(1, int(math.ceil((duration - 0.02) / part_dur)))
    if part_count > 1 and duration - (part_count - 1) * part_dur < 8:
        part_dur = duration / part_count

    prog("split", 0.04, f"Splitting into {part_count} parts…")
    log(f"Long mode: {duration:.1f}s → {part_count} parts × {part_dur:.0f}s, {threads} threads")
    parts = _split_video(clipped, job_dir / "parts" / "source", part_dur, logger=log)
    part_count = len(parts)

    part_opts = replace(opts, clip_start=None, clip_end=None, chunk_long=False,
                        part_duration=0, max_threads=1)
    fracs: dict[int, float] = {}
    results: dict[int, dict[str, Any]] = {}
    lock = threading.Lock()

    def run_one(idx: int, part: dict[str, Any]) -> dict[str, Any]:
        label = f"Part {idx+1}/{part_count}"

        def pp(stage: str, pct: float, msg: str) -> None:
            with lock:
                fracs[idx] = max(fracs.get(idx, 0.0), min(1.0, float(pct)))
                avg = sum(fracs.values()) / max(1, part_count)
            overall = min(0.88, 0.08 + avg * 0.78)
            prog("mux" if stage == "done" else stage, overall, f"{label} • {msg}")

        return _run_single(part["path"], part_opts, job_dir / "parts" / f"part_{idx+1:02d}",
                           on_prog=pp, logger=lambda m, l=label: log(f"[{l}] {m}"))

    prog("upload", 0.08, f"Dubbing {part_count} parts with {threads} thread(s)…")
    with ThreadPoolExecutor(max_workers=min(threads, part_count)) as pool:
        futs = {pool.submit(run_one, p["index"], p): p["index"] for p in parts}
        for f in as_completed(futs):
            idx = futs[f]
            results[idx] = f.result()
            log(f"Part {idx+1}/{part_count} done")

    ordered = [results[i] for i in range(part_count)]
    trans_cues, orig_cues, off = [], [], 0.0
    for part, r in zip(parts, ordered):
        lim = off + float(part["duration"])
        trans_cues.extend(_offset_cues(r.get("translated_cues", []), off, lim))
        orig_cues.extend(_offset_cues(r.get("original_cues", []), off, lim))
        off = lim

    trans_vtt = job_dir / "translated.vtt"
    trans_srt = job_dir / "translated.srt"
    orig_vtt = job_dir / "original.vtt"
    orig_srt = job_dir / "original.srt"
    trans_vtt.write_text(_cues_to_vtt(trans_cues), encoding="utf-8")
    trans_srt.write_text(_cues_to_srt(trans_cues), encoding="utf-8")
    orig_vtt.write_text(_cues_to_vtt(orig_cues), encoding="utf-8")
    orig_srt.write_text(_cues_to_srt(orig_cues), encoding="utf-8")

    prog("mux", 0.90, f"Merging {part_count} parts…")
    dubbed = job_dir / "dubbed_video.mp4"
    dub_mp3 = job_dir / "dubbed_audio.mp3"
    pvids = [r["dubbed_video"] for r in ordered]
    has_video = any(bool(probe_media(p).get("width")) for p in pvids)
    if has_video:
        _concat_videos(pvids, dubbed)
        subprocess.run(["ffmpeg", "-y", "-i", str(dubbed), "-vn", "-c:a", "libmp3lame",
                        "-b:a", "192k", str(dub_mp3)], capture_output=True, text=True, timeout=600)
    else:
        _concat_audio([r["dubbed_audio"] for r in ordered], dub_mp3)
        _audio_to_video(dub_mp3, dubbed)

    final = probe_media(dubbed)
    final_dur = float(final.get("duration") or 0.0)
    trimmed = bool(duration and final_dur and duration > final_dur + 4.0)
    prog("done", 1.0, f"Complete — {part_count} parts merged!")
    first = ordered[0] if ordered else {}
    return {
        "dubbed_video": dubbed, "original_video": clipped, "dubbed_audio": dub_mp3,
        "translated_vtt": trans_vtt, "translated_srt": trans_srt,
        "original_vtt": orig_vtt, "original_srt": orig_srt,
        "source_lang": opts.source_lang, "source_lang_name": SOURCE_NAME_MAP.get(opts.source_lang, opts.source_lang),
        "target_lang": first.get("target_lang", opts.target_lang),
        "target_lang_name": first.get("target_lang_name", TARGET_NAME_MAP.get(opts.target_lang, opts.target_lang.title())),
        "duration": final_dur, "original_duration": duration, "trimmed_by_trial": trimmed,
        "translated_cues": trans_cues, "original_cues": orig_cues,
        "uid": first.get("uid", ""), "file_key": first.get("file_key", ""),
        "chunked": True, "part_count": part_count,
        "part_duration": part_dur, "threads": threads,
        "part_lengths": [round(float(p["duration"]), 2) for p in parts],
    }


def run_pipeline(input_path: Path, opts: DubOptions, job_dir: Path,
                 on_prog=None, logger=None) -> dict[str, Any]:
    if opts.chunk_long and opts.part_duration and opts.part_duration > 0:
        info = probe_media(input_path)
        dur = float(info.get("duration") or 0.0)
        start = max(0.0, float(opts.clip_start or 0.0))
        end = float(opts.clip_end) if opts.clip_end and opts.clip_end > start else dur
        target = max(0.0, end - start)
        if dur and target > float(opts.part_duration) + 0.25:
            return _run_chunked(input_path, opts, job_dir, on_prog, logger)
    r = _run_single(input_path, opts, job_dir, on_prog, logger)
    r.setdefault("chunked", False)
    r.setdefault("part_count", 1)
    r.setdefault("part_duration", int(opts.part_duration or 0))
    r.setdefault("threads", 1)
    return r


# ────────────────────────────────────────────────────────────────────────────
# 11) JOB STATE (in-memory; persists across browser sessions)
# ────────────────────────────────────────────────────────────────────────────
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()


def _start_web_job(job_id: str, source_path: Path | None, video_url: str,
                   opts: DubOptions, display_name: str) -> None:
    def _log(msg: str) -> None:
        with JOBS_LOCK:
            j = JOBS[job_id]
            j["logs"] = (j["logs"] + [f"[{time.strftime('%H:%M:%S')}] {msg}"])[-80:]

    def _prog(stage: str, pct: float, msg: str) -> None:
        with JOBS_LOCK:
            j = JOBS[job_id]
            j["stage"] = stage
            j["progress"] = round(float(pct), 4)
            j["message"] = msg
            j["state"] = "running"

    try:
        job_dir = OUTPUT_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        local_src = source_path
        if local_src is None and video_url:
            _prog("fetch", 0.02, "Downloading remote video…")
            _log(f"Fetching: {video_url[:80]}")
            parsed = urllib.parse.urlparse(video_url)
            fname = _safe_filename(Path(parsed.path).name or "remote_video.mp4")
            if not Path(fname).suffix:
                fname += ".mp4"
            local_src = job_dir / fname
            with requests.get(video_url, stream=True, timeout=60,
                              headers={"User-Agent": "Mozilla/5.0"}) as r:
                if not r.ok:
                    raise DubError(f"Download failed ({r.status_code})")
                with local_src.open("wb") as fh:
                    for ch in r.iter_content(65536):
                        fh.write(ch)
            display_name = fname
        if not local_src or not local_src.exists():
            raise DubError("No valid input")

        res = run_pipeline(local_src, opts, job_dir, on_prog=_prog, logger=_log)
        with JOBS_LOCK:
            j = JOBS[job_id]
            j["state"] = "done"
            j["stage"] = "done"
            j["progress"] = 1.0
            j["message"] = "Dubbing complete!"
            j["finished_at"] = time.time()
            j["result"] = {
                "file_name": display_name,
                "source_lang": res["source_lang"], "source_lang_name": res["source_lang_name"],
                "target_lang": res["target_lang"], "target_lang_name": res["target_lang_name"],
                "duration": res["duration"], "original_duration": res["original_duration"],
                "trimmed_by_trial": res["trimmed_by_trial"],
                "chunked": res.get("chunked", False),
                "part_count": res.get("part_count", 1),
                "part_duration": res.get("part_duration", 0),
                "threads": res.get("threads", 1),
                "part_lengths": res.get("part_lengths", []),
                "translated_cues": res["translated_cues"],
                "original_cues": res["original_cues"],
                "urls": {
                    "dubbed_video": f"/files/{job_id}/dubbed_video.mp4",
                    "original_video": f"/files/{job_id}/{res['original_video'].name}",
                    "dubbed_audio": f"/files/{job_id}/dubbed_audio.mp3",
                    "translated_vtt": f"/files/{job_id}/translated.vtt",
                    "translated_srt": f"/files/{job_id}/translated.srt",
                    "original_vtt": f"/files/{job_id}/original.vtt",
                    "original_srt": f"/files/{job_id}/original.srt",
                },
            }
    except Exception as exc:
        _log(f"ERROR: {exc}")
        with JOBS_LOCK:
            j = JOBS[job_id]
            j["state"] = "error"
            j["stage"] = "error"
            j["message"] = str(exc)
            j["error"] = str(exc)
            j["finished_at"] = time.time()


# ────────────────────────────────────────────────────────────────────────────
# 12) EMBEDDED UI (works standalone, no static files required)
# ────────────────────────────────────────────────────────────────────────────
_UI_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Harmandub — AI Video Dubbing Studio</title>
<style>
:root{--bg:#0a0c14;--panel:#12141f;--panel2:#1a1d2b;--border:#252838;--accent:#7c5cff;--accent2:#00d4aa;--text:#e8ebf5;--muted:#8a90a8;--danger:#ff4d6d;--ok:#00d4aa}
*{box-sizing:border-box;margin:0;padding:0}
body{background:radial-gradient(1200px 600px at 15% -10%,rgba(124,92,255,.15),transparent 60%),radial-gradient(900px 500px at 90% 0%,rgba(0,212,170,.10),transparent 60%),var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;min-height:100vh;line-height:1.5}
.wrap{max-width:960px;margin:0 auto;padding:28px 20px 60px}
header{display:flex;align-items:center;gap:14px;margin-bottom:32px}
.logo{width:46px;height:46px;border-radius:14px;background:linear-gradient(135deg,var(--accent),var(--accent2));display:grid;place-items:center;font-weight:900;font-size:22px;color:#fff;box-shadow:0 8px 30px rgba(124,92,255,.35)}
h1{font-size:23px;font-weight:800;letter-spacing:-.02em}
.tag{color:var(--muted);font-size:12.5px;margin-top:2px}
.card{background:var(--panel);border:1px solid var(--border);border-radius:18px;padding:22px;margin-bottom:18px;box-shadow:0 20px 60px rgba(0,0,0,.35)}
h2{font-size:14px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin-bottom:14px}
#dropzone{border:2px dashed #323650;border-radius:14px;padding:36px 20px;text-align:center;cursor:pointer;transition:.2s;background:var(--panel2)}
#dropzone:hover,#dropzone.drag{border-color:var(--accent);background:rgba(124,92,255,.06)}
#dropzone .big{font-size:16px;font-weight:600;margin-bottom:6px}
#dropzone .small{font-size:12.5px;color:var(--muted)}
.file-picked{margin-top:12px;padding:10px 14px;background:rgba(0,212,170,.1);border:1px solid rgba(0,212,170,.3);border-radius:10px;font-size:13px;color:var(--ok);display:none}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:16px}
@media(max-width:640px){.row{grid-template-columns:1fr}}
label{display:block;font-size:12px;color:var(--muted);margin-bottom:6px;font-weight:600}
input[type=text],input[type=number],select{width:100%;background:var(--panel2);border:1px solid var(--border);color:var(--text);padding:11px 13px;border-radius:10px;font-size:14px;font-family:inherit;outline:none;transition:.15s}
input:focus,select:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(124,92,255,.15)}
.options{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin-top:16px}
.check{display:flex;align-items:center;gap:8px;font-size:13.5px;color:var(--text);cursor:pointer}
.check input{width:16px;height:16px;accent-color:var(--accent)}
.btn{background:linear-gradient(135deg,var(--accent),#5b3dd6);border:none;color:#fff;font-weight:700;font-size:15px;padding:14px 22px;border-radius:12px;cursor:pointer;width:100%;margin-top:18px;transition:.2s;letter-spacing:.01em}
.btn:hover:not(:disabled){transform:translateY(-1px);box-shadow:0 10px 30px rgba(124,92,255,.4)}
.btn:disabled{opacity:.5;cursor:not-allowed}
.bar{height:10px;background:var(--panel2);border-radius:99px;overflow:hidden;margin:14px 0 10px}
.bar > i{display:block;height:100%;width:0%;background:linear-gradient(90deg,var(--accent),var(--accent2));border-radius:99px;transition:width .4s ease}
.stage{display:flex;justify-content:space-between;font-size:13px;color:var(--muted)}
.stage b{color:var(--text);font-weight:600}
.logs{background:#080a10;border:1px solid var(--border);border-radius:10px;padding:12px;font-family:ui-monospace,Menlo,monospace;font-size:11.5px;color:#9aa0b5;max-height:160px;overflow-y:auto;margin-top:14px;white-space:pre-wrap;word-break:break-word}
.dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;margin-top:16px}
.dl a{display:flex;align-items:center;gap:10px;background:var(--panel2);border:1px solid var(--border);padding:12px 14px;border-radius:11px;color:var(--text);text-decoration:none;font-size:13.5px;font-weight:600;transition:.15s}
.dl a:hover{border-color:var(--accent2);background:rgba(0,212,170,.08)}
.dl a span.ic{font-size:18px}
.meta{font-size:12.5px;color:var(--muted);margin-top:8px}
.cue{display:flex;gap:10px;padding:9px 0;border-bottom:1px solid var(--border);font-size:13.5px}
.cue:last-child{border:none}
.cue .ts{color:var(--accent2);font-family:ui-monospace,monospace;font-size:11.5px;min-width:56px;padding-top:2px}
.err{background:rgba(255,77,109,.1);border:1px solid rgba(255,77,109,.4);color:#ff8fa3;padding:12px;border-radius:10px;font-size:13.5px;margin-top:12px}
.hidden{display:none!important}
.tabs{display:flex;gap:8px;margin-bottom:14px}
.tab{padding:8px 16px;background:var(--panel2);border:1px solid var(--border);border-radius:9px;font-size:13px;font-weight:600;cursor:pointer;color:var(--muted)}
.tab.active{background:var(--accent);border-color:var(--accent);color:#fff}
footer{text-align:center;color:var(--muted);font-size:12px;margin-top:30px}
.pill{display:inline-block;padding:3px 10px;background:rgba(0,212,170,.12);color:var(--ok);border-radius:99px;font-size:11.5px;font-weight:600;margin-left:8px}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="logo">H</div>
    <div><h1>Harmandub</h1><div class="tag">AI Video Dubbing Studio — multi-language voiceovers, subtitles &amp; muxing</div></div>
  </header>

  <div class="card" id="setup-card">
    <h2>1 · Source</h2>
    <div id="dropzone">
      <div class="big">Drop a video here</div>
      <div class="small">or click to browse · MP4, MOV, WebM, MP3, M4A</div>
    </div>
    <input type="file" id="file-input" hidden>
    <div class="file-picked" id="file-picked"></div>
    <div class="row">
      <div><label>Or paste a video URL</label><input type="text" id="url-input" placeholder="https://…"></div>
      <div><label>Source language</label><select id="source-lang"></select></div>
    </div>
    <div class="row">
      <div><label>Target language</label><select id="target-lang"></select></div>
      <div><label>Mix mode</label>
        <select id="mix-mode">
          <option value="replace">Replace audio (default)</option>
          <option value="blend">Blend with original</option>
          <option value="dual">Keep both tracks</option>
        </select>
      </div>
    </div>
    <div class="options">
      <label class="check"><input type="checkbox" id="burn-subs"> Burn subtitles into video</label>
      <label class="check"><input type="checkbox" id="chunk-long" checked> Auto-split long videos</label>
      <div><label>Part length (s)</label><input type="number" id="part-duration" value="60" min="15" max="300"></div>
      <div><label>Parallel threads</label><input type="number" id="max-threads" value="2" min="1" max="4"></div>
    </div>
    <button class="btn" id="go-btn">Start Dubbing →</button>
  </div>

  <div class="card hidden" id="job-card">
    <h2>2 · Progress <span class="pill" id="job-pill">running</span></h2>
    <div class="bar"><i id="bar-fill"></i></div>
    <div class="stage"><b id="stage-msg">Starting…</b><span id="stage-pct">0%</span></div>
    <div class="logs" id="logs"></div>
    <div id="err-box" class="err hidden"></div>
  </div>

  <div class="card hidden" id="result-card">
    <h2>3 · Downloads</h2>
    <div class="meta" id="result-meta"></div>
    <div class="dl" id="dl-links"></div>
    <div class="tabs" style="margin-top:20px">
      <div class="tab active" data-tab="translated">Translated</div>
      <div class="tab" data-tab="original">Original</div>
    </div>
    <div id="transcript-box" style="max-height:300px;overflow-y:auto"></div>
  </div>

  <footer>Harmandub · background jobs keep running even if you close this tab</footer>
</div>

<script>
const $ = id => document.getElementById(id);
let pickedFile = null, currentJobId = null, pollTimer = null;
let META = {source_languages:[], target_languages:[]};
let TRANSCRIPTS = {translated:[], original:[]};

async function loadMeta(){
  try{
    const r = await fetch('/api/meta');
    const m = await r.json();
    META = m;
    const srcSel = $('source-lang'), tgtSel = $('target-lang');
    srcSel.innerHTML = m.source_languages.map(l => `<option value="${l.code}">${l.name} (${l.code})</option>`).join('');
    tgtSel.innerHTML = m.target_languages.map(l => `<option value="${l.code}">${l.name}</option>`).join('');
    srcSel.value = 'en-US';
    tgtSel.value = 'spanish';
  }catch(e){ console.error(e); }
}

const dz = $('dropzone'), fi = $('file-input');
dz.onclick = () => fi.click();
dz.ondragover = e => { e.preventDefault(); dz.classList.add('drag'); };
dz.ondragleave = () => dz.classList.remove('drag');
dz.ondrop = e => { e.preventDefault(); dz.classList.remove('drag'); if(e.dataTransfer.files[0]) pick(e.dataTransfer.files[0]); };
fi.onchange = e => { if(e.target.files[0]) pick(e.target.files[0]); };

function pick(f){
  pickedFile = f;
  const el = $('file-picked');
  el.style.display = 'block';
  el.textContent = '✓ ' + f.name + '  (' + (f.size/1024/1024).toFixed(1) + ' MB)';
}

$('go-btn').onclick = async () => {
  if(!pickedFile && !$('url-input').value.trim()){ alert('Pick a file or paste a URL'); return; }
  const fd = new FormData();
  if(pickedFile) fd.append('file', pickedFile);
  const url = $('url-input').value.trim();
  if(url) fd.append('video_url', url);
  fd.append('source_lang', $('source-lang').value);
  fd.append('target_lang', $('target-lang').value);
  fd.append('mix_mode', $('mix-mode').value);
  fd.append('burn_subtitles', $('burn-subs').checked ? 'true' : 'false');
  fd.append('chunk_long', $('chunk-long').checked ? 'true' : 'false');
  fd.append('part_duration', $('part-duration').value);
  fd.append('max_threads', $('max-threads').value);

  $('go-btn').disabled = true;
  $('go-btn').textContent = 'Uploading…';
  $('job-card').classList.remove('hidden');
  $('result-card').classList.add('hidden');
  $('err-box').classList.add('hidden');
  $('logs').textContent = '';
  $('bar-fill').style.width = '0%';

  try{
    const r = await fetch('/api/dub', {method:'POST', body: fd});
    const j = await r.json();
    if(!r.ok){ throw new Error(j.error || 'Upload failed'); }
    currentJobId = j.job_id;
    localStorage.setItem('harmandub_last_job', currentJobId);
    pollJob(currentJobId);
  }catch(e){
    $('err-box').textContent = 'Error: ' + e.message;
    $('err-box').classList.remove('hidden');
    $('go-btn').disabled = false;
    $('go-btn').textContent = 'Start Dubbing →';
  }
};

function pollJob(id){
  if(pollTimer) clearInterval(pollTimer);
  const run = async () => {
    try{
      const r = await fetch('/api/jobs/' + id);
      if(!r.ok) return;
      const j = await r.json();
      renderJob(j);
      if(j.state === 'done' || j.state === 'error'){
        clearInterval(pollTimer);
        $('go-btn').disabled = false;
        $('go-btn').textContent = 'Start Dubbing →';
      }
    }catch(e){}
  };
  run();
  pollTimer = setInterval(run, 2000);
}

function renderJob(j){
  const pct = Math.round((j.progress || 0) * 100);
  $('bar-fill').style.width = pct + '%';
  $('stage-msg').textContent = j.message || j.stage || '';
  $('stage-pct').textContent = pct + '%';
  $('job-pill').textContent = j.state;
  $('job-pill').style.background = j.state === 'done' ? 'rgba(0,212,170,.15)' : j.state === 'error' ? 'rgba(255,77,109,.2)' : 'rgba(124,92,255,.2)';
  $('job-pill').style.color = j.state === 'done' ? '#00d4aa' : j.state === 'error' ? '#ff8fa3' : '#b9a3ff';
  if(j.logs && j.logs.length){
    const box = $('logs');
    box.textContent = j.logs.join('\n');
    box.scrollTop = box.scrollHeight;
  }
  if(j.state === 'error'){
    $('err-box').textContent = 'Error: ' + (j.error || j.message || 'failed');
    $('err-box').classList.remove('hidden');
  }
  if(j.state === 'done' && j.result){
    showResult(j.result);
  }
}

function showResult(r){
  $('result-card').classList.remove('hidden');
  $('result-meta').innerHTML = `<b>${r.file_name}</b> · ${r.source_lang_name} → ${r.target_lang_name} · ${(r.duration||0).toFixed(1)}s` +
    (r.chunked ? ` · <b>${r.part_count} parts × ${r.part_duration}s</b> (${r.threads} threads)` : '') +
    (r.trimmed_by_trial ? ' · <i>trimmed to free-tier length</i>' : '');
  const u = r.urls;
  $('dl-links').innerHTML = [
    ['dubbed_video', '🎬 Dubbed Video (MP4)'],
    ['dubbed_audio', '🎧 Voiceover (MP3)'],
    ['translated_srt', '📝 Translated Subtitles (SRT)'],
    ['translated_vtt', '📝 Translated Subtitles (VTT)'],
    ['original_srt', '📄 Original Subtitles (SRT)'],
    ['original_vtt', '📄 Original Subtitles (VTT)'],
  ].map(([k, label]) => `<a href="${u[k]}?dl=1" download><span class="ic">${label.split(' ')[0]}</span>${label.split(' ').slice(1).join(' ')}</a>`).join('');
  TRANSCRIPTS.translated = r.translated_cues || [];
  TRANSCRIPTS.original = r.original_cues || [];
  renderTranscript('translated');
}

function renderTranscript(which){
  const cues = TRANSCRIPTS[which] || [];
  const box = $('transcript-box');
  if(!cues.length){ box.innerHTML = '<div class="meta">No cues available.</div>'; return; }
  box.innerHTML = cues.map(c => `<div class="cue"><span class="ts">${c.label}</span><span>${escapeHtml(c.text)}</span></div>`).join('');
}

function escapeHtml(s){ return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

document.querySelectorAll('.tab').forEach(t => t.onclick = () => {
  document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
  t.classList.add('active');
  renderTranscript(t.dataset.tab);
});

(async () => {
  await loadMeta();
  const last = localStorage.getItem('harmandub_last_job');
  if(last){
    try{
      const r = await fetch('/api/jobs/' + last);
      if(r.ok){
        const j = await r.json();
        if(j.state === 'running' || j.state === 'queued'){
          currentJobId = last;
          $('job-card').classList.remove('hidden');
          $('go-btn').textContent = 'Job running…';
          pollJob(last);
        } else if(j.state === 'done' && j.result){
          showResult(j.result);
        }
      }
    }catch(e){}
  }
})();
</script>
</body>
</html>"""


# ────────────────────────────────────────────────────────────────────────────
# 13) HTTP SERVER
# ────────────────────────────────────────────────────────────────────────────
def _parse_multipart(rfile: Any, content_type: str, content_length: int,
                     upload_dir: Path) -> tuple[dict[str, str], Path | None, str]:
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type)
    if not m:
        raise ValueError("Missing multipart boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    delim = b"--" + boundary
    fields: dict[str, str] = {}
    saved_path: Path | None = None
    saved_name = ""
    buf = b""
    remaining = content_length
    CHUNK = 256 * 1024

    def _fill(n: int) -> bool:
        nonlocal buf, remaining
        while len(buf) < n and remaining > 0:
            to = min(CHUNK, remaining)
            data = rfile.read(to)
            if not data:
                remaining = 0
                break
            remaining -= len(data)
            buf += data
        return len(buf) >= n

    _fill(len(delim) + 4)
    idx = buf.find(delim)
    if idx == -1:
        raise ValueError("Invalid multipart stream")
    buf = buf[idx + len(delim):]

    while True:
        _fill(4)
        if buf.startswith(b"--"):
            break
        if buf.startswith(b"\r\n"):
            buf = buf[2:]
        while b"\r\n\r\n" not in buf:
            if not _fill(len(buf) + 4096):
                break
        hdr_end = buf.find(b"\r\n\r\n")
        if hdr_end == -1:
            break
        hdr_raw = buf[:hdr_end].decode("utf-8", errors="replace")
        buf = buf[hdr_end + 4:]
        disp = ""
        for line in hdr_raw.split("\r\n"):
            if line.lower().startswith("content-disposition:"):
                disp = line
        nm = re.search(r'name="([^"]+)"', disp)
        fnm = re.search(r'filename="([^"]*)"', disp)
        field_name = nm.group(1) if nm else ""
        file_name = fnm.group(1) if fnm else ""
        marker = b"\r\n" + delim

        if fnm is not None and file_name:
            out_path = upload_dir / f"{uuid.uuid4().hex[:10]}_{_safe_filename(file_name)}"
            saved_name = file_name
            saved_path = out_path
            with out_path.open("wb") as fh:
                while True:
                    _fill(len(marker) + 65536)
                    pos = buf.find(marker)
                    if pos != -1:
                        fh.write(buf[:pos])
                        buf = buf[pos + len(marker):]
                        break
                    safe = max(0, len(buf) - len(marker))
                    if safe > 0:
                        fh.write(buf[:safe])
                        buf = buf[safe:]
                    elif remaining <= 0:
                        fh.write(buf)
                        buf = b""
                        break
        else:
            vb = bytearray()
            while True:
                _fill(len(marker) + 4096)
                pos = buf.find(marker)
                if pos != -1:
                    vb.extend(buf[:pos])
                    buf = buf[pos + len(marker):]
                    break
                safe = max(0, len(buf) - len(marker))
                if safe > 0:
                    vb.extend(buf[:safe])
                    buf = buf[safe:]
                elif remaining <= 0:
                    vb.extend(buf)
                    buf = b""
                    break
            fields[field_name] = vb.decode("utf-8", errors="replace")
    return fields, saved_path, saved_name


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _file(self, path: Path, download_name: str | None = None,
              as_attach: bool = False) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".vtt":
            ctype = "text/vtt; charset=utf-8"
        elif path.suffix == ".srt":
            ctype = "text/plain; charset=utf-8"

        rng = self.headers.get("Range")
        start, end, status = 0, size - 1, 200
        if rng and rng.startswith("bytes=") and size > 0:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(size - 1, int(m.group(2)))
                if start <= end < size:
                    status = 206
                else:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return

        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download_name and as_attach:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(65536, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except BrokenPipeError:
                    break
                left -= len(chunk)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path

        if p == "/health":
            return self._json({"ok": True, "service": "harmandub",
                               "ffmpeg": bool(shutil.which("ffmpeg")),
                               "jobs": len(JOBS)})

        if p in ("/", "/index.html"):
            custom = STATIC_DIR / "harmandub.html"
            if custom.exists():
                return self._file(custom)
            raw = _UI_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if p == "/api/meta":
            return self._json({
                "source_languages": [{"code": c, "name": n} for c, n in SOURCE_LANGUAGES],
                "target_languages": [{"code": c, "name": n} for c, n in TARGET_LANGUAGES],
                "ffmpeg": bool(shutil.which("ffmpeg")),
            })

        if p == "/api/jobs":
            with JOBS_LOCK:
                items = [
                    {"id": j["id"], "state": j["state"], "stage": j["stage"],
                     "progress": j["progress"], "message": j["message"],
                     "file_name": j["file_name"],
                     "source_lang": j["source_lang"], "target_lang": j["target_lang"],
                     "created_at": j["created_at"], "result": j.get("result")}
                    for j in sorted(JOBS.values(), key=lambda x: x["created_at"], reverse=True)[:15]
                ]
            return self._json({"jobs": items})

        if p.startswith("/api/jobs/"):
            jid = p.split("/api/jobs/", 1)[1].strip("/")
            with JOBS_LOCK:
                j = JOBS.get(jid)
                if not j:
                    return self._json({"error": "Job not found"}, 404)
                return self._json(j)

        is_dl = "dl=1" in parsed.query
        if p.startswith("/files/"):
            rel = urllib.parse.unquote(p[len("/files/"):])
            target = (OUTPUT_DIR / rel).resolve()
            if OUTPUT_DIR.resolve() not in target.parents:
                return self.send_error(403)
            return self._file(target, download_name=target.name, as_attach=is_dl)

        if p.startswith("/uploads/"):
            rel = urllib.parse.unquote(p[len("/uploads/"):])
            target = (UPLOAD_DIR / rel).resolve()
            if UPLOAD_DIR.resolve() not in target.parents:
                return self.send_error(403)
            return self._file(target, download_name=target.name, as_attach=is_dl)

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/dub":
            return self._json({"error": "Not found"}, 404)

        ctype = self.headers.get("Content-Type", "")
        clen = int(self.headers.get("Content-Length") or 0)
        if clen <= 0 or clen > 2 * 1024 ** 3:
            return self._json({"error": "Invalid Content-Length"}, 400)

        try:
            if "multipart/form-data" in ctype:
                fields, saved_path, saved_name = _parse_multipart(
                    self.rfile, ctype, clen, UPLOAD_DIR
                )
            elif "application/json" in ctype:
                raw = self.rfile.read(clen)
                fields = {k: str(v) for k, v in json.loads(raw).items()}
                saved_path, saved_name = None, ""
            else:
                return self._json({"error": "Unsupported Content-Type"}, 415)
        except Exception as exc:
            return self._json({"error": f"Upload parse error: {exc}"}, 400)

        video_url = fields.get("video_url", "").strip()
        if not saved_path and not video_url:
            return self._json({"error": "Provide a video file or URL"}, 400)

        src_lang = fields.get("source_lang", "en-US").strip()
        tgt_lang = fields.get("target_lang", "spanish").strip().lower()
        if src_lang not in SOURCE_CODE_SET:
            src_lang = "en-US"
        if tgt_lang not in TARGET_CODE_SET:
            tgt_lang = "spanish"

        def _f(name: str, default: float | None = None):
            v = fields.get(name, "").strip()
            if not v:
                return default
            try:
                return float(v)
            except ValueError:
                return default

        opts = DubOptions(
            source_lang=src_lang, target_lang=tgt_lang,
            translate_enabled=fields.get("translate_enabled", "true").lower() in ("1", "true", "on"),
            speaker_count=fields.get("speaker_count", "auto").strip() or "auto",
            multiple_speaker=fields.get("multiple_speaker", "true").lower() in ("1", "true", "on"),
            audio_description=fields.get("audio_description", "false").lower() in ("1", "true", "on"),
            mix_mode=fields.get("mix_mode", "replace") if fields.get("mix_mode") in ("replace", "blend", "dual") else "replace",
            dub_volume=_f("dub_volume", 1.0) or 1.0,
            orig_volume=_f("orig_volume", 0.22) if _f("orig_volume", 0.22) is not None else 0.22,
            burn_subtitles=fields.get("burn_subtitles", "false").lower() in ("1", "true", "on"),
            clip_start=_f("clip_start"),
            clip_end=_f("clip_end"),
            chunk_long=fields.get("chunk_long", "true").lower() in ("1", "true", "on"),
            part_duration=max(15, min(300, int(_f("part_duration", 60) or 60))),
            max_threads=max(1, min(4, int(_f("max_threads", 2) or 2))),
        )

        job_id = uuid.uuid4().hex[:10]
        display = saved_name or (Path(urllib.parse.urlparse(video_url).path).name or "remote_video.mp4")
        with JOBS_LOCK:
            JOBS[job_id] = {
                "id": job_id, "state": "queued", "stage": "queued",
                "progress": 0.01, "message": "Queued…",
                "file_name": display, "source_lang": opts.source_lang,
                "target_lang": opts.target_lang, "created_at": time.time(),
                "finished_at": None, "logs": [], "result": None, "error": None,
            }

        t = threading.Thread(
            target=_start_web_job,
            args=(job_id, saved_path, video_url, opts, display),
            daemon=True,
        )
        t.start()
        return self._json({"job_id": job_id, "status_url": f"/api/jobs/{job_id}"}, 202)


# ────────────────────────────────────────────────────────────────────────────
# 14) ENTRY POINT (Render / Railway aware)
# ────────────────────────────────────────────────────────────────────────────
def main() -> int:
    parser = argparse.ArgumentParser(description="Harmandub AI Video Dubbing Studio")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8910")))
    parser.add_argument("--dub", help="CLI: input file path")
    parser.add_argument("--from-lang", default="en-US", dest="from_lang")
    parser.add_argument("--to-lang", default="spanish", dest="to_lang")
    parser.add_argument("--mix", default="replace", choices=["replace", "blend", "dual"])
    parser.add_argument("--burn-subs", action="store_true")
    parser.add_argument("--part-length", type=int, default=60)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--no-split", action="store_true")
    parser.add_argument("-o", "--output", default="dubbed_output.mp4")
    args = parser.parse_args()

    if args.dub:
        inp = Path(args.dub).resolve()
        if not inp.exists():
            print(f"Input not found: {inp}", file=sys.stderr)
            return 1
        opts = DubOptions(
            source_lang=args.from_lang, target_lang=args.to_lang.lower(),
            mix_mode=args.mix, burn_subtitles=args.burn_subs,
            chunk_long=not args.no_split,
            part_duration=max(15, min(300, args.part_length)),
            max_threads=max(1, min(4, args.threads)),
        )
        job_dir = OUTPUT_DIR / f"cli_{uuid.uuid4().hex[:8]}"
        res = run_pipeline(
            inp, opts, job_dir,
            on_prog=lambda st, p, m: print(f"[{int(p*100):3d}%] {st}: {m}"),
            logger=lambda m: print(f"  → {m}"),
        )
        out = Path(args.output).resolve()
        shutil.copyfile(res["dubbed_video"], out)
        print(f"✓ Dubbed video: {out}")
        print(f"✓ Audio MP3   : {res['dubbed_audio']}")
        print(f"✓ Subtitles   : {res['translated_srt']}")
        return 0

    # Web server
    def _shutdown(signum, frame):
        print(f"\n[server] signal {signum} received — shutting down…", flush=True)
        sys.exit(0)

    try:
        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)
    except Exception:
        pass

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Harmandub Studio → http://{args.host}:{args.port}", flush=True)
    print(f"  FFmpeg: {'ready' if FFMPEG_OK else 'NOT FOUND'}", flush=True)
    print(f"  Work dir: {WORK_ROOT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
