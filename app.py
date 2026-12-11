import json
import os
import re
import sys
import glob
import shutil
import base64
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from flask import Flask, jsonify, send_file

CST = timezone(timedelta(hours=8))
APP_VERSION = "questions-v6-human-prompts"

# Standard API prices in USD per million tokens: input, output, cache read, cache write.
# https://platform.claude.com/docs/en/about-claude/pricing
# https://developers.openai.com/api/docs/pricing
# https://docs.z.ai/guides/overview/pricing
MODEL_RATES = {
    "claude-fable-5-2": (8, 40, .20, 10),
    "claude-fable-5-1": (10, 50, .25, 12.5),
    "claude-opus-5-5": (4, 20, .20, 5),
    "claude-opus-5": (5, 25, .50, 6.25),
    "claude-opus-4-8": (5, 25, .50, 6.25),
    "claude-opus-4-7": (5, 25, .50, 6.25),
    "claude-opus-4-6": (5, 25, .50, 6.25),
    "claude-sonnet-5-5": (2, 10, .10, 2.5),
    "claude-sonnet-5": (2, 10, .20, 2.5),
    "claude-sonnet-4-6": (3, 15, .30, 3.75),
    "claude-haiku-5-5": (.10, .50, .01, .125),
    "claude-haiku-4-5": (1, 5, .10, 1.25),
    "gpt-5.5": (5, 30, .50, 0),
    "gpt-5.6-sol": (5, 30, .50, 0),
    "gpt-5.6-terra": (2, 12, .20, 0),
    "gpt-6.1-sol": (2, 10, .10, 0),
    "gpt-6.2-astra": (8, 40, .40, 0),
    "gpt-6.2-sol": (2, 10, .10, 0),
    "gpt-6-astra": (10, 50, 1, 0),
    "gpt-6-sol": (2, 10, .20, 0),
    "glm-4.7": (.60, 2.20, .11, 0),
    "glm-5.2": (1.40, 4.40, .26, 0),
}
PROVIDER_FACTORS = {"claude": .67, "gpt": .52636, "glm": 1}
DAILY_QUOTA_CNY = 1000
# Calibrated quota conversion from the existing pricing scale, not an exchange rate.
QUOTA_CNY_PER_PRICED_USD = 2


def add_quota_cost(row, model, inp, out, cache_read, cache_write=0, write_1h=0):
    model = model.lower().rsplit("/", 1)[-1]
    provider = model.split("-", 1)[0]
    if provider == "claude":
        model = model.replace(".", "-")
    model = re.sub(r"-(?:thinking|\d{8}|\d{4}-\d{2}-\d{2})$", "", model)
    rates = MODEL_RATES.get(model)
    if rates is None:
        row["unpriced_tokens"] = row.get("unpriced_tokens", 0) + inp + out + cache_read + cache_write
        return
    input_price, output_price, read_price, write_price = rates
    if model == "claude-haiku-5-5" and inp + cache_read + cache_write > 100_000:
        input_price, output_price, read_price, write_price = (.50, 2.50, .05, .625)
    # Unspecified Claude cache writes use the 5-minute rate.
    write_1h = min(cache_write, write_1h)
    cost = (inp * input_price + out * output_price + cache_read * read_price
            + (cache_write - write_1h) * write_price + write_1h * 2 * input_price)
    key = provider + "_quota_usd"
    row[key] = row.get(key, 0) + cost * PROVIDER_FACTORS[provider] / 1_000_000

# ---------------------------------------------------------------------------
# 「对话数」= 我本人在聊天框提交的 question 数
# 口径：中文提问 + 业务类斜杠命令；运维命令(/compact /model ...)、纯英文追问(continue)不计。
# 噪声全部靠结构字段排除，不靠语种判定 —— 自动摘要/技能正文/子 agent 提示本身就是中文。
# ---------------------------------------------------------------------------
ZH_RE = re.compile(r"[一-鿿]")

# Claude Code 自动注入、非本人输入的成对文本块
AUTO_BLOCK_RE = re.compile(
    r"<(system-reminder|ide_[a-z_]*|local-command-stdout|user-prompt-submit-hook|task-notification)>.*?</\1>",
    re.DOTALL,
)
CMD_NAME_RE = re.compile(r"<command-name>([^<]*)</command-name>")
CMD_ARGS_RE = re.compile(r"<command-args>([^<]*)</command-args>")

# 运维/控制类斜杠命令：是操作不是提问，不计入 question
OPS_COMMANDS = {
    "compact", "clear", "model", "config", "cost", "status", "help", "resume",
    "exit", "quit", "login", "logout", "doctor", "memory", "mcp", "hooks",
    "permissions", "agents", "context", "usage", "todos", "tasks", "export",
    "rewind", "statusline", "release-notes", "upgrade", "terminal-setup",
    "vim", "privacy-settings", "install-github-app", "add-dir", "output-style",
    "bug", "fast", "workflows", "sandbox",
}

# Codex 在每条提交前自动拼接的 IDE 上下文抬头
CODEX_IDE_CTX_RE = re.compile(
    r"^#\s*Context from my IDE setup:.*?##\s*My request(?: for Codex)?:", re.DOTALL
)


def is_ops_command(name):
    name = name.lstrip("/").strip()
    return name in OPS_COMMANDS or name.startswith("switch-")


def claude_question_text(entry):
    """取出该条 user 记录里『我在聊天框敲的内容』；非本人提交返回 None。"""
    if entry.get("type") != "user":
        return None

    # 结构过滤：子 agent 提示 / 技能正文注入 / compact 自动摘要 / 后台任务通知
    if entry.get("isSidechain") or entry.get("isMeta") or entry.get("isCompactSummary"):
        return None
    if (entry.get("origin") or {}).get("kind") == "task-notification":
        return None

    content = entry.get("message", {}).get("content", "")
    if isinstance(content, str):
        raw = content
    else:
        # 只看 text 块，tool_result / image / document 一律不是提问
        raw = "\n".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    if not raw.strip():
        return None

    cmd = CMD_NAME_RE.search(raw)
    if cmd:
        name = cmd.group(1).strip()
        if is_ops_command(name):
            return None
        args = CMD_ARGS_RE.search(raw)
        return f"{name} {args.group(1).strip()}".strip() if args else name

    text = AUTO_BLOCK_RE.sub("", raw).strip()
    if not text:
        return None
    # 残留未闭合的自动块 / 中断标记，都不是我敲的
    if text.startswith("<") or text.startswith("[Request interrupted"):
        return None
    if not ZH_RE.search(text):
        return None
    return text


def codex_question_text(payload):
    """取出 Codex 一次聊天框提交的正文；非提问返回 None。"""
    text = CODEX_IDE_CTX_RE.sub("", payload.get("message") or "").strip()
    if is_internal_question_reply(text):
        return None
    if not text or not ZH_RE.search(text):
        return None
    return text


def codex_response_item_text(payload):
    """解析新版 response_item/message 中的用户正文。

    新版 Codex 日志把自动注入的 AGENTS/环境上下文和用户输入都记录为
    role=user 消息，但通过 content_item_kinds 区分两者。
    """
    metadata = payload.get("internal_chat_message_metadata_passthrough") or {}
    kinds = metadata.get("content_item_kinds") or []
    if any(kind in {"agents_md.instructions", "environments.environment_context"}
           for kind in kinds):
        return None
    content = payload.get("content") or []
    if isinstance(content, str):
        raw = content
    else:
        raw = "\n".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "input_text"
        )
    return codex_question_text({"message": raw})


def is_internal_question_reply(text):
    """内部交互回执不是用户提示词，不应出现在问答记录中。"""
    text = (text or "").strip()
    return (
        text.startswith("<send_user_message_question_reply>")
        or bool(re.match(r"^taskId=[^\n]+[;；]\s*module=", text))
        or bool(re.match(r"^你是\s*Codex\s*实施者[。\s]*阶段\s*[A-Z]", text))
    )

def is_automated_agent_prompt(text):
    """Recognize dispatched agent tasks without hiding user discussions of agents."""
    return automated_prompt_reason(text) is not None


def automated_prompt_reason(text):
    """Only match dispatch envelopes, never language, length or agent mentions."""
    text = (text or "").strip()
    if is_internal_question_reply(text):
        return "internal-reply-or-dispatch"
    if (text.startswith("You are running as a local coding agent for a Multica workspace.")
            and "Your assigned issue ID is:" in text
            and ("multica issue get" in text or "[NEW COMMENT]" in text)):
        return "multica-dispatch"
    if (re.match(r"^身份\s*[:：]", text)
            and re.search(r"(?:^|\n)\s*目标\s*[:：]", text)
            and re.search(r"(?:^|\n)\s*规则\s*[:：]", text)
            and (re.search(r"本次运行的编号\s*是\s*\S+", text)
                 or re.match(r"^身份\s*[:：]\s*你是任务[^\n]+的子任务\s", text))):
        return "stage-dispatch"
    if (re.match(r"^身份\s*[:：]\s*FSU (?:开发计划修订者|代码开发(?:与自审)? agent 的)", text)
            and re.search(r"(?:task|commit-task)\.json", text)
            and "multica-shell-trial" in text):
        return "coding-dispatch"
    if (text.startswith("# fsu-dev 任务单：")
            and "身份：你是 run " in text and "的子任务 " in text):
        return "fsu-dev-dispatch"
    if (re.match(r"^taskId=[^\n]+[;；]\s*module=", text)
            or re.match(r"^你是\s*Codex\s*实施者[。\s]*阶段\s*[A-Z]", text)):
        return "legacy-stage-dispatch"
    if (re.match(r"^这是你复现 FS3X-\d+ 的那个会话。", text)
            and "本次运行编号" in text and "规则：先读" in text):
        return "verification-dispatch"
    if (text.startswith("修复自审意见。必须使用已有开发会话 ")
            and "任务单：" in text and "multica-shell-trial" in text):
        return "review-repair"
    if (text.startswith("上一次调用因为模型服务或网络故障中断了（")
            and "请接着本会话已有的进度继续" in text):
        return "automatic-retry"
    if (text.startswith("设计已受理：") and "sourceText" in text
            and "selfCheck" in text and "现在按 role.md 和 card.md" in text):
        return "card-design-accepted"
    if text.startswith("阻断申请没有通过核验，不算阻断。逐条补齐"):
        return "block-validation"
    if (text.startswith("阻断申请通过了核验，按规定先质询一次。")
            and "challengeReplies" in text):
        return "block-challenge"
    if text.startswith("校验未通过，结果见下。只改指出的问题，重新自检通过后再输出回执；已经做过的界面操作不要重做。"):
        return "validation-feedback"
    if (text.startswith("你刚才提交的结果没有通过验收，原文如下。")
            and "重新提交回执" in text and "UI 动作不重放" in text):
        return "acceptance-feedback"
    if (text.startswith("脚本已通过校验，但 FSU 没有停在工程选择页：")
            and "不要改代码，然后重新输出回执" in text):
        return "environment-feedback"
    if (text.startswith("环境记录已通过校验，但程序看到 FSU 还不能开始编卡：")
            and "environment.md" in text):
        return "environment-feedback"
    if (text.startswith("继续：还有 ") and "张卡没有编写（" in text
            and "全部写完并逐卡自审后运行完整自检，通过后再输出回执" in text):
        return "card-continuation"
    if (text.startswith("这是接口连通性测试，不要读写任何文件、不要执行命令。")
            and "outcome=blocked" in text and "reportMarkdown=测试" in text):
        return "schema-probe"
    return None


def codex_automation_reason(metadata):
    """Session provenance supplements text detection for inherited/probe prompts."""
    source = metadata.get("source")
    if isinstance(source, dict) and "subagent" in source:
        return "subagent-session"
    cwd = (metadata.get("cwd") or "").replace("\\", "/").lower()
    if source == "exec" and any(part in cwd for part in (
        "/.skill-tests/", "/schema-probe", "/codex-model-probe",
        "/.tmp-jira/", "/fsu-explore-dev/library-ab/",
        "/multica-shell-trial/chain-setup", "/tests/.tmp/smoke/",
    )):
        return "automated-probe-session"
    return None


def to_cst(ts):
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone(CST).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ts[:16].replace("T", " ")

app = Flask(__name__)
CLAUDE_DIR = os.path.expanduser("~/.claude/projects")
CODEX_DIR = os.path.expanduser("~/.codex/sessions")
ARCHIVE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "usage_archive")
CLAUDE_ARCHIVE_DIR = os.path.join(ARCHIVE_DIR, "claude", "projects")
CODEX_ARCHIVE_DIR = os.path.join(ARCHIVE_DIR, "codex", "sessions")
REMOTE_HOST = "10.10.10.33"
REMOTE_USER_ROOT = r"C:\Users\test"
REMOTE_ARCHIVE_DIR = os.path.join(ARCHIVE_DIR, "remote")
USAGE_MD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "use.md")
USAGE_TABLE_HEADER = "| Date | Tool | Conversations | Input Tokens | Output Tokens | Cache Tokens | Total Tokens |"
USAGE_TABLE_DIVIDER = "| --- | --- | ---: | ---: | ---: | ---: | ---: |"
USAGE_COLUMN = " Usage (Total / Claude / GPT) |"
MODEL_MD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model.md")
PROMPTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")
DASHBOARD_MD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.md")
# 增量缓存：每个 jsonl 解析一次，按 (体积, mtime) 判断是否需要重解析。
# 缓存单位是「文件」而不是「天」—— 实测有 28 个 Claude 会话文件横跨多天（最长 6 天），
# 按天缓存无法正确失效；而 (message.id, requestId) 去重键和提问 uuid 都不跨文件出现，
# 所以按文件缓存的结果与全量扫描逐字节等价。
CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".usage_cache.json")
EXCLUDED_DATES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "excluded_dates.json")
with open(EXCLUDED_DATES_PATH, encoding="utf-8") as f:
    EXCLUDED_DATES = frozenset(json.load(f))
CACHE_VERSION = APP_VERSION + ":excluded=" + ",".join(sorted(EXCLUDED_DATES))


def excluded_entry(entry):
    ts = entry.get("timestamp") or (entry.get("snapshot") or {}).get("timestamp", "")
    return to_cst(ts)[:10] in EXCLUDED_DATES


def filtered_log_lines(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                yield line
                continue
            if not excluded_entry(entry):
                yield line


def copy_filtered_log(src_path, dst_path):
    lines = list(filtered_log_lines(src_path))
    if os.path.exists(dst_path):
        with open(dst_path, encoding="utf-8") as f:
            if f.readlines() == lines:
                return
    tmp = dst_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.writelines(lines)
    os.replace(tmp, dst_path)
    shutil.copystat(src_path, dst_path)


def empty_day():
    return {
        "conversations": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0,
        "codex_conversations": 0, "codex_input": 0, "codex_output": 0,
        "codex_cache_read": 0, "codex_reasoning": 0, "codex_total": 0,
    }


def yesterday_str():
    return (datetime.now(CST) - timedelta(days=1)).strftime("%Y-%m-%d")


def today_str():
    return datetime.now(CST).strftime("%Y-%m-%d")

# 单条提问落盘上限；超出的基本是粘贴进去的审核/复核意见，直接截断
PROMPT_MAX_CHARS = 500
PROMPT_SECRET_RE = re.compile(
    r"(?:glpat-[A-Za-z0-9_.-]{12,}|ghp_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})"
)


def redact_prompt_secrets(text):
    return PROMPT_SECRET_RE.sub("[凭据已隐藏]", text)


PROMPT_FILES = {
    "claude": ("prompt-claude.md", "Claude Code"),
    "codex": ("prompt-codex.md", "Codex"),
}

def archive_jsonl_tree(src_root, dst_root):
    if not os.path.isdir(src_root):
        return

    for src_path in glob.glob(os.path.join(src_root, "**", "*.jsonl"), recursive=True):
        try:
            rel_path = os.path.relpath(src_path, src_root)
            dst_path = os.path.join(dst_root, rel_path)
            os.makedirs(os.path.dirname(dst_path), exist_ok=True)

            should_copy = not os.path.exists(dst_path)
            if not should_copy:
                src_stat = os.stat(src_path)
                dst_stat = os.stat(dst_path)
                should_copy = src_stat.st_size != dst_stat.st_size or src_stat.st_mtime > dst_stat.st_mtime

            if should_copy:
                copy_filtered_log(src_path, dst_path)
        except Exception:
            continue

def archive_logs():
    archive_jsonl_tree(CLAUDE_DIR, CLAUDE_ARCHIVE_DIR)
    archive_jsonl_tree(CODEX_DIR, CODEX_ARCHIVE_DIR)
    return sync_remote_logs()


def remote_file_manifest():
    roots = [os.path.join(REMOTE_USER_ROOT, ".claude", "projects"),
             os.path.join(REMOTE_USER_ROOT, ".codex", "sessions")]
    root_list = ",".join("'" + path.replace("'", "''") + "'" for path in roots)
    script = (
        "$roots = @(" + root_list + "); "
        "$rows = foreach ($root in $roots) { if (Test-Path -LiteralPath $root) { "
        "Get-ChildItem -LiteralPath $root -Filter '*.jsonl' -File -Recurse | ForEach-Object { "
        "$relative = $_.FullName.Substring($root.Length).TrimStart('\\'); "
        "[PSCustomObject]@{ path=$root; relative=$relative; length=$_.Length; ticks=$_.LastWriteTimeUtc.Ticks } } } }; "
        "$rows | ConvertTo-Json -Compress"
    )
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", REMOTE_HOST,
         "powershell.exe -NoProfile -EncodedCommand " + encoded],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    output = result.stdout.strip()
    if not output:
        return []
    rows = json.loads(output)
    return rows if isinstance(rows, list) else [rows]


def remote_archive_path(row):
    category = "claude" if row["path"].lower().endswith(".claude\\projects") else "codex"
    rel_root = "projects" if category == "claude" else "sessions"
    return os.path.join(REMOTE_ARCHIVE_DIR, category, rel_root,
                        *row["relative"].replace("\\", "/").split("/"))


def sync_remote_file(row):
    destination = remote_archive_path(row)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    temporary = destination + ".sync"
    remote_path = row["path"].replace("\\", "/") + "/" + row["relative"].replace("\\", "/")
    subprocess.run(
        ["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
         REMOTE_HOST + ":" + remote_path, temporary],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    timestamp = int(row["ticks"]) / 10_000_000 - 62135596800
    os.utime(temporary, (timestamp, timestamp))
    os.replace(temporary, destination)


def remote_sync_error(exc):
    if isinstance(exc, subprocess.TimeoutExpired):
        return "sync_timeout"
    if isinstance(exc, subprocess.CalledProcessError) and "timed out" in (exc.stderr or "").lower():
        return "connection_timeout"
    return "failed"


def sync_remote_logs():
    try:
        rows = remote_file_manifest()
    except Exception as exc:
        print("远端日志暂不可用，继续使用已同步数据: %s" % exc, file=sys.stderr)
        return remote_sync_error(exc)

    changed = []
    for row in rows:
        destination = remote_archive_path(row)
        try:
            stat = os.stat(destination)
            timestamp = int(row["ticks"]) / 10_000_000 - 62135596800
            if stat.st_size == int(row["length"]) and abs(stat.st_mtime - timestamp) < 1:
                continue
        except OSError:
            pass
        changed.append(row)

    failures = 0
    errors = set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(sync_remote_file, row) for row in changed]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                failures += 1
                errors.add(remote_sync_error(exc))
    if changed:
        print("远端日志同步: %d 个文件，%d 个失败" % (len(changed) - failures, failures))
    return next((error for error in ("connection_timeout", "sync_timeout", "failed") if error in errors), None)


def file_stamp(path):
    st = os.stat(path)
    return "%d:%d" % (st.st_size, int(st.st_mtime))


def unique_claude_logs(paths):
    # A worktree switch can copy an existing session into the new project.
    # Compare only matching session names and keep files with distinct history.
    sessions = defaultdict(list)
    for path in paths:
        sessions[os.path.basename(path)].append(path)

    for copies in sessions.values():
        if len(copies) == 1:
            yield copies[0]
            continue
        try:
            ordered = sorted(copies, key=os.path.getsize, reverse=True)
        except OSError:
            yield from copies
            continue
        retained = []
        for path in ordered:
            if any(is_log_prefix(path, longer) for longer in retained):
                continue
            retained.append(path)
            yield path


def is_log_prefix(path, longer_path):
    try:
        with open(path, "rb") as shorter, open(longer_path, "rb") as longer:
            while chunk := shorter.read(1024 * 1024):
                if chunk != longer.read(len(chunk)):
                    return False
            return True
    except OSError:
        return False


def load_cache():
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            cache = json.load(f)
        if cache.get("version") != CACHE_VERSION:
            return {}
        return cache.get("files") or {}
    except Exception:
        return {}


def save_cache(files, changed=True):
    # 没有任何文件重解析时不必重写（整表 dump 是热路径上最贵的一步）
    if not changed and os.path.exists(CACHE_PATH):
        return
    try:
        tmp = CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": CACHE_VERSION, "files": files}, f)
        os.replace(tmp, CACHE_PATH)
    except Exception:
        pass


def parse_claude_file(jsonl_path):
    """解析单个 Claude 会话文件，返回可缓存的中间结果（不含跨文件状态）。"""
    session_id = os.path.splitext(os.path.basename(jsonl_path))[0]
    session = {"id": session_id, "project": os.path.basename(os.path.dirname(jsonl_path)),
               "messages": 0, "input": 0, "output": 0, "cache_read": 0, "last_active": ""}
    days = defaultdict(empty_day)
    model_totals = defaultdict(lambda: defaultdict(int))
    prompt_records = {}
    user_msgs = {}
    uuid_to_parent = {}
    last_question_uuid = None
    seen_local = set()

    try:
        with open(jsonl_path, encoding="utf-8") as f:
            lines = [entry for l in f if l.strip()
                     if not excluded_entry(entry := json.loads(l))]
    except Exception:
        return None

    for entry in lines:
        if entry.get("uuid") and entry.get("parentUuid"):
            uuid_to_parent[entry["uuid"]] = entry["parentUuid"]

    for entry in lines:
        ts = entry.get("timestamp", "")
        try:
            cst_dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(CST) if ts else None
        except Exception:
            cst_dt = None
        day = cst_dt.strftime("%Y-%m-%d") if cst_dt else ""

        if entry.get("type") == "user":
            text = claude_question_text(entry)
            if text:
                uuid = entry.get("uuid")
                user_msgs[uuid] = {"text": text, "ts": ts}
                if uuid not in prompt_records:
                    prompt_records[uuid] = {
                        "source": "claude", "session": session_id, "ts": to_cst(ts),
                        "text": text, "reply": "", "input": 0, "output": 0, "failed": False,
                    }
                last_question_uuid = uuid

        elif entry.get("type") == "assistant" and entry.get("isApiErrorMessage"):
            if last_question_uuid in prompt_records:
                prompt_records[last_question_uuid]["failed"] = True

        elif entry.get("type") == "assistant":
            msg = entry.get("message", {})
            usage = msg.get("usage", {})
            inp = usage.get("input_tokens", 0)
            out = usage.get("output_tokens", 0)
            cr = usage.get("cache_read_input_tokens", 0)
            cw = usage.get("cache_creation_input_tokens", 0)
            if not (inp or out):
                continue

            msg_id = msg.get("id")
            dedup_key = (msg_id, entry.get("requestId"))
            if msg_id:
                if dedup_key in seen_local:
                    continue
                seen_local.add(dedup_key)

            session["input"] += inp
            session["output"] += out
            session["cache_read"] += cr
            if ts:
                session["last_active"] = to_cst(ts)
            if day:
                days[day]["input"] += inp
                days[day]["output"] += out
                days[day]["cache_read"] += cr
                days[day]["cache_write"] += cw
                model = msg.get("model") or entry.get("model") or "unknown"
                model_totals[day][model] += inp + out + cr + cw
                cache_creation = usage.get("cache_creation") or {}
                add_quota_cost(days[day], model, inp, out, cr, cw,
                               cache_creation.get("ephemeral_1h_input_tokens", 0))

            cur_uuid = entry.get("parentUuid")
            key = None
            for _ in range(200):
                if not cur_uuid:
                    break
                if cur_uuid in user_msgs:
                    key = cur_uuid
                    break
                cur_uuid = uuid_to_parent.get(cur_uuid)
            if key and key in prompt_records:
                record = prompt_records[key]
                reply_text = summarize_response(msg.get("content", ""))
                if reply_text and reply_text != "[代码实现]":
                    existing = record["reply"]
                    if existing and existing != "[代码实现]":
                        record["reply"] = existing + " " + reply_text
                    else:
                        record["reply"] = reply_text
                record["input"] += inp + cr + cw
                record["output"] += out

    return {
        "session": session,
        "days": dict(days),
        "model_totals": {day: dict(totals) for day, totals in model_totals.items()},
        "prompts": list(prompt_records.values()),
    }


def parse_codex_file(jsonl_path):
    """解析单个 Codex 会话文件，返回可缓存的中间结果。"""
    days = defaultdict(empty_day)
    model_totals = defaultdict(lambda: defaultdict(int))
    prompts = []
    try:
        with open(jsonl_path, encoding="utf-8") as f:
            lines = []
            for line in f:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    lines.append(entry)
                except Exception:
                    continue
    except Exception:
        return None

    failed_turns = set()
    automated_session = any(
        codex_automation_reason(entry.get("payload") or {})
        for entry in lines if entry.get("type") == "session_meta"
    )
    for entry in lines:
        payload = entry.get("payload") or {}
        if entry.get("type") == "event_msg" and payload.get("type") == "task_complete":
            if payload.get("error") is not None or payload.get("last_agent_message") is None:
                failed_turns.add(payload.get("turn_id"))

    current_turn = None
    current_model = "unknown"
    current_record = None
    seen_in_turn = set()
    previous_usage = None
    previous_usage_day = ""
    for entry in lines:
        payload = entry.get("payload", {})
        if entry.get("type") == "turn_context":
            current_turn = (payload or {}).get("turn_id")
            current_model = (payload or {}).get("model") or "unknown"
            current_record = None
            continue

        is_event_user = entry.get("type") == "event_msg" and payload.get("type") == "user_message"
        is_response_user = (entry.get("type") == "response_item"
                            and payload.get("type") == "message"
                            and payload.get("role") == "user")
        if is_event_user or is_response_user:
            if automated_session:
                current_record = None
                continue
            if excluded_entry(entry):
                current_record = None
                continue
            if is_response_user:
                metadata = payload.get("internal_chat_message_metadata_passthrough") or {}
                current_turn = metadata.get("turn_id") or current_turn
                text = codex_response_item_text(payload)
            else:
                text = codex_question_text(payload)
            if not text:
                continue
            if (current_turn, text) in seen_in_turn:
                continue
            seen_in_turn.add((current_turn, text))
            current_record = {
                "source": "codex", "ts": to_cst(entry.get("timestamp", "")), "text": text,
                "reply": "", "input": 0, "output": 0, "failed": current_turn in failed_turns,
            }
            prompts.append(current_record)
            continue

        if entry.get("type") != "event_msg" or payload.get("type") != "token_count":
            continue

        ts = entry.get("timestamp", "")
        try:
            cst_dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(CST) if ts else None
        except Exception:
            cst_dt = None
        if not cst_dt:
            continue

        day = cst_dt.strftime("%Y-%m-%d")
        info = payload.get("info") or {}
        cumulative = info.get("total_token_usage")
        usage = info.get("last_token_usage") or {}
        if cumulative is not None:
            crossed_excluded_gap = any(previous_usage_day < date < day for date in EXCLUDED_DATES)
            if previous_usage is not None and not crossed_excluded_gap and all(
                cumulative.get(key, 0) >= previous_usage.get(key, 0)
                for key in ("input_tokens", "output_tokens", "total_tokens")
            ):
                # Status updates can repeat last_token_usage without new usage.
                usage = {key: max(0, value - previous_usage.get(key, 0))
                         for key, value in cumulative.items()}
            previous_usage = cumulative
            previous_usage_day = day
        elif usage:
            previous_usage = None
        # Keep the baseline across excluded dates to avoid charging their usage later.
        if excluded_entry(entry) or not any(usage.values()):
            continue
        usage = dict(usage)
        # Cached input and reasoning output are subsets, not extra tokens.
        usage["total_tokens"] = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        if not usage["total_tokens"]:
            continue
        if current_record is not None:
            current_record["input"] += usage.get("input_tokens", 0)
            current_record["output"] += usage.get("output_tokens", 0)
        days[day]["codex_input"] += usage.get("input_tokens", 0)
        days[day]["codex_output"] += usage.get("output_tokens", 0)
        days[day]["codex_cache_read"] += usage.get("cached_input_tokens", 0)
        days[day]["codex_reasoning"] += usage.get("reasoning_output_tokens", 0)
        days[day]["codex_total"] += usage.get("total_tokens", 0)
        model_totals[day][current_model] += usage.get("total_tokens", 0)
        cached = usage.get("cached_input_tokens", 0)
        add_quota_cost(days[day], current_model, max(0, usage.get("input_tokens", 0) - cached),
                       usage.get("output_tokens", 0), cached)

    return {
        "days": dict(days),
        "model_totals": {day: dict(totals) for day, totals in model_totals.items()},
        "prompts": prompts,
    }

def recorded_usage_dates():
    dates = set()
    if not os.path.exists(USAGE_MD):
        return dates

    try:
        with open(USAGE_MD, encoding="utf-8") as f:
            for line in f:
                match = re.match(r"\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
                if match:
                    dates.add(match.group(1))
    except Exception:
        pass
    return dates


def load_model_usage():
    """读取已落盘的模型日汇总，供页面快速构建悬停排行。"""
    daily = defaultdict(dict)
    if not os.path.exists(MODEL_MD):
        return daily

    try:
        with open(MODEL_MD, encoding="utf-8") as f:
            for line in f:
                match = re.match(r"\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*([^|]+?)\s*\|\s*(\d+)\s*\|", line)
                if match:
                    day, model, total = match.groups()
                    daily[day][model] = int(total)
    except Exception:
        pass
    return daily


def display_model_usage(day, saved_model_totals, current_model_totals):
    """历史日期使用落盘快照，当天使用本次扫描的实时模型汇总。"""
    today = datetime.now(CST).strftime("%Y-%m-%d")
    source = current_model_totals if day == today else saved_model_totals
    return source.get(day, {})


def recorded_model_dates():
    return set(load_model_usage().keys())

def has_usage(row):
    return any(row.get(key, 0) for key in (
        "conversations",
        "input",
        "output",
        "cache_read",
        "cache_write",
        "codex_conversations",
        "codex_input",
        "codex_output",
        "codex_cache_read",
        "codex_reasoning",
        "codex_total",
    ))

def quota_cost_cny(row, provider):
    return row.get(f"{provider}_quota_usd", 0) * QUOTA_CNY_PER_PRICED_USD


def format_daily_usage_cell(row):
    if row is None:
        return "—"
    claude = quota_cost_cny(row, "claude")
    gpt = quota_cost_cny(row, "gpt")
    total = claude + gpt + quota_cost_cny(row, "glm")
    marker = "*" if row.get("unpriced_tokens") else ""
    return f"{total / DAILY_QUOTA_CNY:.2%}{marker} / {claude / DAILY_QUOTA_CNY:.2%} / {gpt / DAILY_QUOTA_CNY:.2%}"


def write_usage_header(file):
    file.write(f"# Daily Usage\n\n{USAGE_TABLE_HEADER}{USAGE_COLUMN}\n{USAGE_TABLE_DIVIDER} ---: |\n")


def backfill_usage_column(daily):
    if not os.path.exists(USAGE_MD):
        return
    with open(USAGE_MD, encoding="utf-8", newline="") as f:
        lines = f.readlines()
    if not any(line.rstrip("\r\n") == USAGE_TABLE_HEADER for line in lines):
        return

    for i, line in enumerate(lines):
        content = line.rstrip("\r\n")
        ending = line[len(content):]
        if content == USAGE_TABLE_HEADER:
            lines[i] = content + USAGE_COLUMN + ending
        elif content == USAGE_TABLE_DIVIDER:
            lines[i] = content + " ---: |" + ending
        else:
            match = re.match(r"\| (\d{4}-\d{2}-\d{2}) \| (Claude Code|Codex) \|", content)
            if match:
                day, tool = match.groups()
                cell = format_daily_usage_cell(daily.get(day)) if tool == "Claude Code" else ""
                lines[i] = f"{content} {cell} |{ending}"

    tmp = USAGE_MD + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.writelines(lines)
    os.replace(tmp, USAGE_MD)


def format_daily_usage_rows(record_date, row):
    claude_conversations = row.get("conversations", 0)
    claude_input = row.get("input", 0)
    claude_output = row.get("output", 0)
    claude_cache = row.get("cache_read", 0) + row.get("cache_write", 0)
    claude_total = claude_input + claude_output + claude_cache

    codex_conversations = row.get("codex_conversations", 0)
    codex_input = row.get("codex_input", 0)
    codex_output = row.get("codex_output", 0)
    codex_cache = row.get("codex_cache_read", 0)
    codex_total = row.get("codex_total", 0) or (codex_input + codex_output)
    usage = format_daily_usage_cell(row)

    return [
        f"| {record_date} | Claude Code | {claude_conversations} | {claude_input} | {claude_output} | {claude_cache} | {claude_total} | {usage} |\n",
        f"| {record_date} | Codex | {codex_conversations} | {codex_input} | {codex_output} | {codex_cache} | {codex_total} |  |\n",
    ]

def append_pending_usage_records(daily):
    today = datetime.now(CST).strftime("%Y-%m-%d")
    backfill_usage_column(daily)
    recorded_dates = recorded_usage_dates()
    latest_recorded_date = max(recorded_dates) if recorded_dates else None
    pending_dates = [
        day for day in sorted(daily.keys())
        if day < today
        and day not in recorded_dates
        and (latest_recorded_date is None or day > latest_recorded_date)
        and has_usage(daily[day])
    ]
    if not pending_dates:
        return

    os.makedirs(os.path.dirname(USAGE_MD), exist_ok=True)
    needs_header = not os.path.exists(USAGE_MD) or os.path.getsize(USAGE_MD) == 0
    with open(USAGE_MD, "a", encoding="utf-8", newline="\n") as f:
        if needs_header:
            write_usage_header(f)
        for day in pending_dates:
            f.writelines(format_daily_usage_rows(day, daily[day]))


def append_pending_model_records(model_totals):
    """按 use.md 的增量规则，把昨天及更早的模型 Token 快照追加到 model.md。"""
    today = datetime.now(CST).strftime("%Y-%m-%d")
    recorded_dates = recorded_model_dates()
    latest_recorded_date = max(recorded_dates) if recorded_dates else None
    pending_dates = [
        day for day in sorted(model_totals.keys())
        if day < today
        and day not in recorded_dates
        and (latest_recorded_date is None or day > latest_recorded_date)
        and any(model_totals[day].values())
    ]
    if not pending_dates:
        return

    needs_header = not os.path.exists(MODEL_MD) or os.path.getsize(MODEL_MD) == 0
    with open(MODEL_MD, "a", encoding="utf-8", newline="\n") as f:
        if needs_header:
            f.write("# Daily Model Usage\n\n")
            f.write("| Date | Model | Total Tokens |\n")
            f.write("| --- | --- | ---: |\n")
        for day in pending_dates:
            for model, total in sorted(model_totals[day].items(), key=lambda item: item[1], reverse=True):
                f.write(f"| {day} | {model} | {total} |\n")

def write_daily_prompt_files(prompts):
    """按天落盘我的提问记录（不含 AI 回答）。

    生成时机与 use.md 一致：只处理「昨天及更早」的日期，已生成过的文件不重写，
    所以每天首次打开页面时自然补出前一天的记录。
    """
    today = datetime.now(CST).strftime("%Y-%m-%d")
    grouped = defaultdict(list)
    for item in prompts:
        if is_automated_agent_prompt(item.get("text")):
            continue
        day = item["ts"][:10]
        if len(day) == 10 and day < today:
            grouped[(day, item["source"])].append(item)

    written = 0
    for (day, source), items in sorted(grouped.items()):
        if source not in PROMPT_FILES:
            continue
        filename, title = PROMPT_FILES[source]
        path = os.path.join(PROMPTS_DIR, day, filename)
        if os.path.exists(path):
            continue

        items.sort(key=lambda x: x["ts"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("# %s %s 我的提问\n\n" % (day, title))
            f.write("> 共 %d 条；仅本人在聊天框提交的内容，不含 AI 回答，单条超 %d 字截断。\n\n"
                    % (len(items), PROMPT_MAX_CHARS))
            for idx, item in enumerate(items, 1):
                text = redact_prompt_secrets(item["text"])
                if len(text) > PROMPT_MAX_CHARS:
                    text = text[:PROMPT_MAX_CHARS].rstrip() + "…"
                f.write("## %d. %s\n\n%s\n\n" % (idx, item["ts"][11:16], text.strip()))
        written += 1
    return written

def rewrite_usage_records(daily):
    """按当前口径整表重算 use.md，原文件备份为 use.md.bak。口径变更后执行一次即可。"""
    today = datetime.now(CST).strftime("%Y-%m-%d")
    days = [d for d in sorted(daily) if d < today and has_usage(daily[d])]

    if os.path.exists(USAGE_MD):
        shutil.copy2(USAGE_MD, USAGE_MD + ".bak")

    with open(USAGE_MD, "w", encoding="utf-8", newline="\n") as f:
        write_usage_header(f)
        for day in days:
            f.writelines(format_daily_usage_rows(day, daily[day]))
    return len(days)

def write_dashboard(daily, total_sessions):
    """把卡片口径的汇总落到 dashboard.md，作为人可读的快照。

    截止到今天，与页面卡片完全同源；每次访问覆盖重写。
    """
    s = build_summary(daily, total_sessions)
    cutoff = s["cutoff_date"]
    cost_in = (s["claude_input"] * 3 + s["total_cache_read"] * 0.3 + s["total_cache_write"] * 3.75) / 1e6
    cost_out = s["total_output"] * 15 / 1e6

    lines = [
        "# Dashboard 汇总\n\n",
        "> 统计区间：%s ~ %s（含今天，截至当前同步时点）\n" % (s["first_date"], cutoff),
        "> 口径 %s，Claude + Codex 全含；每次打开页面按增量重算后覆盖本文件。\n\n" % APP_VERSION,
        "| 指标 | 数值 | 明细 |\n",
        "| --- | ---: | --- |\n",
        "| 总提问次数 | %d | Claude %d / Codex %d，共 %d 个会话 |\n" % (
            s["total_prompts"], s["total_conversations"], s["total_codex_conversations"], s["total_sessions"]),
        "| 总输入 Token | %d | Claude %d / Codex %d（净输入，Codex 原始值 %d 含缓存），缓存命中 %d，≈ $%.2f |\n" % (
            s["total_input"], s["claude_input"], s["codex_input"], s["codex_input_raw"],
            s["total_cache_read"], cost_in),
        "| 总输出 Token | %d | Claude %d / Codex %d，缓存写入 %d，≈ $%.2f |\n" % (
            s["total_output"], s["claude_output"], s["codex_output"], s["total_cache_write"], cost_out),
        "| 活跃天数 | %d | Claude %d / Codex %d，首次使用 %s |\n" % (
            s["active_days"], s["claude_active_days"], s["codex_active_days"], s["first_date"]),
    ]
    try:
        with open(DASHBOARD_MD, "w", encoding="utf-8", newline="\n") as f:
            f.writelines(lines)
    except Exception:
        pass


def summarize_response(content):
    if isinstance(content, list):
        parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        text = "\n".join(parts)
    else:
        text = str(content)

    has_code = "```" in text

    # remove code blocks
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    # remove html tags
    text = re.sub(r"<[^>]+>", "", text)
    # remove markdown bold/italic markers
    text = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", text)
    # remove markdown headers
    text = re.sub(r"^#{1,3}\s+", "", text, flags=re.MULTILINE)
    # remove bullet list markers
    text = re.sub(r"^\s*[-*]\s+", "", text, flags=re.MULTILINE)
    # remove numbered list markers
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)
    # remove inline code
    text = re.sub(r"`[^`]+`", "", text)
    # collapse blank lines
    text = re.sub(r"\n{2,}", "\n", text).strip()

    if not text:
        return ""

    ascii_ratio = sum(1 for c in text if ord(c) < 128) / len(text)
    if ascii_ratio > 0.85:
        return ""

    # keep only non-empty lines
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    # prefer lines with Chinese characters (conversational content)
    zh_lines = [l for l in lines if any('一' <= c <= '鿿' for c in l)]
    picked = zh_lines if zh_lines else lines

    # take up to 4 lines, each capped at 60 chars
    result_lines = []
    for l in picked:
        if len(result_lines) >= 4:
            break
        result_lines.append(l[:60] + ("…" if len(l) > 60 else ""))

    result = "\n".join(result_lines)
    if has_code:
        result += "　[含代码]"
    return result

def collapse_failed_resubmissions(prompts):
    """同一条提问因为报错反复提交，只算一次。

    两端同一条规则：按时间排序后，若相邻两条内容完全相同、且前一条没拿到任何有效回复
    （Codex 的 turn 报错 / Claude 的 isApiErrorMessage / 压根没有回复），则丢掉前一条，
    保留最后那次（通常是终于成功的一次）。

    注意只在「前一条没回复」时才合并。相邻同文但两次都拿到了各自不同回答的，是真的问了
    两次（例如连着两次「截图」问的是不同东西），必须各计一次，不能按内容盲去重。
    """
    for item in prompts:
        if item["source"] == "claude" and item["output"] == 0:
            item["failed"] = True

    kept = []
    for item in sorted(prompts, key=lambda x: (x["source"], x["ts"])):
        if (kept
                and kept[-1]["source"] == item["source"]
                and kept[-1]["text"] == item["text"]
                and kept[-1].get("failed")):
            kept[-1] = item
            continue
        kept.append(item)
    return kept

def load_data():
    sync_error = archive_logs()

    cache = load_cache()
    fresh = {}
    reparsed = 0

    claude_files = sorted(glob.glob(os.path.join(CLAUDE_ARCHIVE_DIR, "**", "*.jsonl"), recursive=True))
    codex_files = sorted(glob.glob(os.path.join(CODEX_ARCHIVE_DIR, "**", "*.jsonl"), recursive=True))
    claude_files += sorted(glob.glob(os.path.join(REMOTE_ARCHIVE_DIR, "claude", "projects", "**", "*.jsonl"), recursive=True))
    codex_files += sorted(glob.glob(os.path.join(REMOTE_ARCHIVE_DIR, "codex", "sessions", "**", "*.jsonl"), recursive=True))
    claude_files = list(unique_claude_logs(claude_files))

    claude_parts = []
    codex_parts = []
    for path, kind, bucket in ([(p, "claude", claude_parts) for p in claude_files] +
                               [(p, "codex", codex_parts) for p in codex_files]):
        try:
            stamp = file_stamp(path)
        except Exception:
            continue
        hit = cache.get(path)
        if hit and hit.get("stamp") == stamp:
            fresh[path] = hit
            bucket.append(hit["data"])
            continue
        data = parse_claude_file(path) if kind == "claude" else parse_codex_file(path)
        if data is None:
            continue
        reparsed += 1
        fresh[path] = {"stamp": stamp, "data": data}
        bucket.append(data)

    # 缓存内容变化（重解析过、或有文件被删导致条目要清理）时才落盘
    save_cache(fresh, changed=bool(reparsed) or len(fresh) != len(cache))

    daily = defaultdict(empty_day)
    model_totals = defaultdict(lambda: defaultdict(int))
    sessions = []
    prompts = []

    for data in claude_parts + codex_parts:
        for day, vals in data["days"].items():
            for key in ("claude_quota_usd", "gpt_quota_usd", "glm_quota_usd", "unpriced_tokens"):
                daily[day][key] = daily[day].get(key, 0) + vals.get(key, 0)

    for data in claude_parts:
        sessions.append(dict(data["session"]))
        for day, vals in data["days"].items():
            tgt = daily[day]
            for k in ("input", "output", "cache_read", "cache_write"):
                tgt[k] += vals[k]
        for day, totals in data.get("model_totals", {}).items():
            for model, total in totals.items():
                model_totals[day][model] += total
        prompts.extend(dict(p) for p in data["prompts"])

    for data in codex_parts:
        for day, vals in data["days"].items():
            tgt = daily[day]
            for k in ("codex_input", "codex_output", "codex_cache_read", "codex_reasoning", "codex_total"):
                tgt[k] += vals[k]
        for day, totals in data.get("model_totals", {}).items():
            for model, total in totals.items():
                model_totals[day][model] += total
        prompts.extend(dict(p) for p in data["prompts"])

    # 缓存中也可能保留旧版未清理的 IDE 上下文和自动任务提示词。
    for p in prompts:
        p["text"] = redact_prompt_secrets(p["text"])
        if p["source"] == "codex":
            p["text"] = CODEX_IDE_CTX_RE.sub("", p["text"]).strip()
    prompts = collapse_failed_resubmissions(prompts)
    # Codex 的 request_user_input 回执会以伪提示词形式写入日志，隐藏它们。
    prompts = [p for p in prompts
               if not is_internal_question_reply(p.get("text"))
               and not is_automated_agent_prompt(p.get("text"))]

    # 每日/每会话的提问数一律从最终列表反推，保证「对话数 == 提示词条数」是结构性成立的
    cutoff = today_str()
    session_counts = defaultdict(int)
    for item in prompts:
        day = item["ts"][:10]
        if len(day) == 10:
            key = "conversations" if item["source"] == "claude" else "codex_conversations"
            daily[day][key] += 1
        if item["source"] == "claude":
            session_counts[item["session"]] += 1
    for session in sessions:
        session["messages"] = session_counts.get(session["id"], 0)
    sessions = [s for s in sessions if s["messages"] > 0]

    # 会话数与其他卡片同口径：统计到当前日期
    claude_sessions = len({i["session"] for i in prompts
                           if i["source"] == "claude" and i["ts"][:10] <= cutoff})
    codex_sessions = sum(1 for data in codex_parts
                         if any(p["ts"][:10] <= cutoff for p in data["prompts"]))

    append_pending_usage_records(daily)
    append_pending_model_records(model_totals)
    write_daily_prompt_files(prompts)

    sessions.sort(key=lambda x: x["last_active"], reverse=True)
    prompts.sort(key=lambda x: x["ts"], reverse=True)
    saved_model_totals = load_model_usage()
    # Codex 的 input_tokens 含缓存，剥离出净输入才能和 Claude 的 input 同口径比较
    daily_list = [dict(
        {"date": k},
        codex_input_net=max(0, v["codex_input"] - v["codex_cache_read"]),
        models=[{"name": name, "total": total} for name, total in
                sorted(display_model_usage(k, saved_model_totals, model_totals).items(),
                       key=lambda item: item[1], reverse=True)],
        **{f"{provider}_quota_cny": quota_cost_cny(v, provider) for provider in PROVIDER_FACTORS},
        **v,
    )
                  for k, v in sorted(daily.items(), reverse=True)]

    summary = build_summary(daily, claude_sessions + codex_sessions, reparsed)
    write_dashboard(daily, claude_sessions + codex_sessions)

    return {
        "summary": summary,
        "remote_sync": {"host": REMOTE_HOST, "error": sync_error},
        "daily": daily_list,
        "sessions": sessions[:50],
        "prompts": prompts,
    }


def build_summary(daily, total_sessions, reparsed=0):
    """卡片口径：统计至当前日期，且 Claude + Codex 全含。

    token 一律从 daily 反推 —— sessions 只装 Claude，且被 messages>0 过滤掉了
    「有消耗但无中文提问」的会话，用它汇总会同时漏掉 Codex 和那部分 Claude。
    """
    cutoff = today_str()
    days = {d: v for d, v in daily.items() if d <= cutoff}

    claude_input = sum(v["input"] for v in days.values())
    claude_output = sum(v["output"] for v in days.values())
    cache_read = sum(v["cache_read"] for v in days.values())
    cache_write = sum(v["cache_write"] for v in days.values())
    # Codex 的 input_tokens 已含缓存（cached_input_tokens 是其子集）
    codex_input = sum(v["codex_input"] for v in days.values())
    codex_cache_read = sum(v["codex_cache_read"] for v in days.values())
    # 与 Claude 同口径的净输入：把缓存部分剥离出来
    codex_input_net = max(0, codex_input - codex_cache_read)
    # output_tokens already includes reasoning_output_tokens.
    codex_output = sum(v["codex_output"] for v in days.values())

    return {
        "app_version": APP_VERSION,
        "app_file": __file__,
        "cwd": os.getcwd(),
        "archive_dir": ARCHIVE_DIR,
        "cutoff_date": cutoff,
        "daily_quota_cny": DAILY_QUOTA_CNY,
        "reparsed_files": reparsed,
        "total_conversations": sum(v["conversations"] for v in days.values()),
        "total_codex_conversations": sum(v["codex_conversations"] for v in days.values()),
        "total_prompts": sum(v["conversations"] + v["codex_conversations"] for v in days.values()),
        "total_sessions": total_sessions,
        # 净输入与缓存互不重叠，两张卡加起来不会把缓存算两遍
        "total_input": claude_input + codex_input_net,
        "total_output": claude_output + codex_output,
        "total_cache_read": cache_read + codex_cache_read,
        "total_cache_write": cache_write,
        "claude_input": claude_input,
        "claude_output": claude_output,
        "codex_input": codex_input_net,
        "codex_input_raw": codex_input,
        "codex_output": codex_output,
        "active_days": len(days),
        # 当天该工具有任何记录（提问或 token）就算一个活跃日；两者并集 == active_days
        "claude_active_days": sum(1 for v in days.values() if v["conversations"]
                                  or v["input"] or v["output"] or v["cache_read"] or v["cache_write"]),
        "codex_active_days": sum(1 for v in days.values() if v["codex_conversations"]
                                 or v["codex_input"] or v["codex_output"] or v["codex_cache_read"]),
        "first_date": min(days.keys()) if days else "-",
    }


@app.route("/api/stats")
def stats():
    return jsonify(load_data())

@app.route("/")
def index():
    return send_file("index.html")

if __name__ == "__main__":
    if "--rewrite-usage" in sys.argv:
        rows = {r["date"]: r for r in load_data()["daily"]}
        print("use.md 已按当前口径重写：%d 天（原文件备份为 use.md.bak）" % rewrite_usage_records(rows))
    else:
        print("Claude Code 统计面板已启动: http://localhost:5678")
        app.run(port=5678, debug=False)
