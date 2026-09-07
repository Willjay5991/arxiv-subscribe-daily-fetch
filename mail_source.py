"""POP3 input and durable local state; independent of the digest/model pipeline."""

from __future__ import annotations

import datetime as dt
import email.policy
import getpass
import hashlib
import json
import os
import poplib
import sqlite3
import ssl
import time
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
from pathlib import Path

BEIJING = dt.timezone(dt.timedelta(hours=8))
DEFAULTS = {"host": "mail.nwpu.edu.cn", "port": 995, "timeout": 60,
            "subject": "cs daily Subj-class mailing"}


class MailError(RuntimeError):
    pass


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def load_mail_config(path: Path) -> dict:
    settings = dict(DEFAULTS)
    if path.exists():
        supplied = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(supplied, dict) or set(supplied) - set(DEFAULTS):
            raise MailError("邮箱配置仅允许 host、port、timeout、subject；凭据请使用环境变量或交互输入。")
        settings.update(supplied)
    elif path.name != "mail_config.json":
        raise MailError("找不到指定的邮箱配置文件。")
    if not isinstance(settings["host"], str) or not settings["host"].strip():
        raise MailError("邮箱服务器地址不能为空。")
    if type(settings["port"]) is not int or not 1 <= settings["port"] <= 65535:
        raise MailError("邮箱端口必须是 1–65535 的整数。")
    if not isinstance(settings["timeout"], (int, float)) or not 0 < settings["timeout"] <= 300:
        raise MailError("邮箱超时必须介于 0 和 300 秒之间。")
    if not isinstance(settings["subject"], str) or not settings["subject"].rstrip("*").strip():
        raise MailError("匹配主题不能为空。")
    return settings


def subject_matches(subject: str, pattern: str) -> bool:
    """Match a whitespace-normalized subject against the configured pattern.

    The pattern is treated as a stable prefix: a trailing ``*`` is optional
    and stripped, and a subject matches when it equals the prefix or
    continues it with a space. arXiv appends a changing mailing-sequence
    number after the stable prefix, so an exact historical subject also
    keeps matching unchanged.
    """
    prefix = pattern.rstrip("*").rstrip()
    if not prefix:
        return False
    return subject == prefix or subject.startswith(prefix + " ")


def _local_secret(path: Path | None, label: str) -> str:
    if path is None or not path.exists():
        return ""
    try:
        # One value per file. Keep all meaningful password characters, removing
        # only the line ending commonly added by text editors.
        return path.read_text(encoding="utf-8").lstrip("\ufeff").rstrip("\r\n")
    except OSError as exc:
        raise MailError(f"无法读取本地{label}文件：{path}") from exc


def credentials(user_file: Path | None = None, password_file: Path | None = None) -> tuple[str, str]:
    username = os.environ.get("ARXIV_MAIL_USER", "").strip()
    if not username:
        username = _local_secret(user_file, "邮箱登录名").strip()
    if not username:
        username = input("学校邮箱登录用户名（与 Foxmail 一致）：").strip()
    password = os.environ.get("ARXIV_MAIL_PASSWORD", "")
    if not password:
        password = _local_secret(password_file, "邮箱密码")
    if not password:
        password = getpass.getpass("邮箱密码或客户端授权码（输入不显示）：")
    if not username or not password:
        raise MailError("邮箱用户名和密码不能为空。")
    return username, password


def header_metadata(raw: bytes) -> tuple[str, str | None, str]:
    message = BytesHeaderParser(policy=email.policy.default).parsebytes(raw)
    subject = " ".join(str(message.get("Subject", "")).split())
    for value in message.get_all("Received", []):
        if ";" not in value:
            continue
        try:
            timestamp = parsedate_to_datetime(value.rsplit(";", 1)[1].strip())
            if timestamp.tzinfo is not None:
                return subject, timestamp.astimezone(BEIJING).date().isoformat(), "Received"
        except (ValueError, TypeError, OverflowError):
            continue
    try:
        timestamp = parsedate_to_datetime(message.get("Date", ""))
        if timestamp.tzinfo is not None:
            return subject, timestamp.astimezone(BEIJING).date().isoformat(), "Date"
    except (ValueError, TypeError, OverflowError):
        pass
    return subject, None, "unknown"


class MailStore:
    def __init__(self, output: Path, settings: dict, username: str):
        # Do not persist the login name or credentials in cache metadata.
        self.account = digest_bytes(json.dumps([settings["host"], settings["port"], username]).encode())
        self.root = output / "archive" / "mail" / self.account
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "index.sqlite3")
        self.db.execute("CREATE TABLE IF NOT EXISTS messages (uid TEXT PRIMARY KEY, subject TEXT, day TEXT, source TEXT, downloaded TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS completed (day TEXT PRIMARY KEY, fingerprint TEXT, md_hash TEXT, bib_hash TEXT)")
        self.db.commit()

    def close(self):
        self.db.close()

    def completed(self, day: str, fingerprint: str, output: Path) -> bool:
        row = self.db.execute("SELECT fingerprint, md_hash, bib_hash FROM completed WHERE day=?", (day,)).fetchone()
        md, bib = output / f"{day}.md", output / f"{day}.bib"
        return bool(row and row[0] == fingerprint and md.exists() and bib.exists()
                    and row[1] == digest_bytes(md.read_bytes()) and row[2] == digest_bytes(bib.read_bytes()))

    def mark_completed(self, day: str, fingerprint: str, md: Path, bib: Path):
        self.db.execute("INSERT OR REPLACE INTO completed VALUES (?, ?, ?, ?)",
                        (day, fingerprint, digest_bytes(md.read_bytes()), digest_bytes(bib.read_bytes())))
        self.db.commit()

    def fetch(self, settings: dict, username: str, password: str, day: dt.date) -> list[Path]:
        client = None
        target = day.isoformat()
        expected_subject = " ".join(settings["subject"].split())
        try:
            print("正在连接邮箱（POP3 SSL）……", flush=True)
            client = poplib.POP3_SSL(settings["host"], settings["port"],
                                     timeout=settings["timeout"], context=ssl.create_default_context())
            try:
                client.user(username)
            except poplib.error_proto:
                raise MailError("邮箱服务器拒绝了登录名。请把 Foxmail“账号设置”中的登录用户名原样写入 .arxiv_mail_user；不要使用显示名称。") from None
            try:
                client.pass_(password)
            except poplib.error_proto:
                raise MailError("邮箱服务器拒绝了密码或客户端授权码，或该邮箱当前被 POP3 锁定。请核对 .arxiv_mail_password，确认 POP3 已开启；若 Foxmail 正在收信，稍后重试。") from None
            try:
                entries = []
                for line in client.uidl()[1]:
                    number, uid = line.split(maxsplit=1)
                    entries.append((int(number), "uid:" + uid.decode("ascii")))
            except poplib.error_proto:
                print("服务器不支持 UIDL：本次将扫描全部邮件头。", flush=True)
                entries = [(int(line.split()[0]), None) for line in client.list()[1]]
            print(f"服务器共有 {len(entries)} 封邮件；首次扫描可能较久，之后仅检查新增邮件头。", flush=True)
            top_supported = True
            scanned = 0
            last_progress = time.monotonic()
            for index, (number, uid) in enumerate(entries, 1):
                row = self.db.execute("SELECT subject, day, source, downloaded FROM messages WHERE uid=?", (uid,)).fetchone() if uid else None
                full = None
                if row is None:
                    headers = None
                    if top_supported:
                        try:
                            headers = b"\r\n".join(client.top(number, 0)[1]) + b"\r\n\r\n"
                        except poplib.error_proto:
                            top_supported = False
                            print("服务器不支持 TOP：改为完整读取邮件以检查邮件头，速度可能较慢。", flush=True)
                    if headers is None:
                        full = b"\r\n".join(client.retr(number)[1]) + b"\r\n"
                        headers = full.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                    subject, received_day, source = header_metadata(headers)
                    if uid is None:
                        # Without UIDL, identical headers can have different bodies.
                        # Fetch matching messages to establish a content identity.
                        if subject_matches(subject, expected_subject) and received_day == target:
                            if full is None:
                                full = b"\r\n".join(client.retr(number)[1]) + b"\r\n"
                            uid = "body:" + digest_bytes(full)
                        else:
                            uid = "header:" + digest_bytes(headers)
                    # In the UIDL fallback path reuse any previously downloaded body.
                    old = self.db.execute("SELECT downloaded FROM messages WHERE uid=?", (uid,)).fetchone()
                    downloaded = old[0] if old else None
                    self.db.execute("INSERT OR REPLACE INTO messages VALUES (?, ?, ?, ?, ?)", (uid, subject, received_day, source, downloaded))
                    self.db.commit()
                    row = subject, received_day, source, downloaded
                    scanned += 1
                subject, received_day, source, downloaded = row
                if subject_matches(subject, expected_subject):
                    if source == "Date":
                        print(f"提示：目标主题邮件缺少可解析的 Received 时间，使用 Date：{received_day}。", flush=True)
                    elif source == "unknown":
                        print("提示：目标主题邮件缺少带时区的有效日期，无法判断接收日，已跳过。", flush=True)
                    if received_day == target:
                        name = f"{target}-{digest_bytes(uid.encode())}.eml"
                        path = self.root / name
                        if not downloaded or not path.exists():
                            if full is None:
                                full = b"\r\n".join(client.retr(number)[1]) + b"\r\n"
                            atomic_write(path, full)
                            self.db.execute("UPDATE messages SET downloaded=? WHERE uid=?", (name, uid))
                            self.db.commit()
                now = time.monotonic()
                if index % 100 == 0 or index == len(entries) or now - last_progress >= 10:
                    print(f"邮箱扫描 {index}/{len(entries)}，本次读取 {scanned} 封邮件头。", flush=True)
                    last_progress = now
            # Include retained local messages even if removed on the server later.
            rows = self.db.execute("SELECT subject, downloaded FROM messages WHERE day=? AND downloaded IS NOT NULL ORDER BY uid", (target,))
            paths = [self.root / downloaded for stored_subject, downloaded in rows if subject_matches(stored_subject, expected_subject)]
            if any(not path.exists() for path in paths):
                raise MailError("已下载的邮件归档缺失且服务器未能补回；请恢复归档后重试。")
            return list(dict.fromkeys(paths))
        except MailError:
            raise
        except ssl.SSLCertVerificationError:
            raise MailError("邮箱服务器证书验证失败，请检查系统时间或联系学校邮箱管理员。") from None
        except (OSError, EOFError, poplib.error_proto):
            raise MailError("POP3 收件失败或连接中断；已扫描和已下载的数据已保留，请重新运行。") from None
        finally:
            if client is not None:
                try:
                    client.quit()
                except (OSError, EOFError, poplib.error_proto):
                    try:
                        client.close()
                    except OSError:
                        pass
