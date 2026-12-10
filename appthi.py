import csv
import os
import random
import re
import uuid
from collections import defaultdict
from datetime import datetime
import pymupdf
from flask import Flask, make_response, redirect, render_template_string, request, url_for

app = Flask(__name__)

# Đặt tên file PDF cùng thư mục (ví dụ "test.pdf" hoặc "test_2.pdf")
PDF_PATH = "test.pdf"
SCORE_LOG_CSV = "lich_su_diem.csv"

QUESTIONS_PER_QUIZ = 50
SESSIONS = {}


def extract_pdf_text(pdf_path: str) -> str:
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"Không tìm thấy file PDF: '{pdf_path}'")
    doc = pymupdf.open(pdf_path)
    pages = [page.get_text("text") for page in doc]
    doc.close()
    return "\n".join(pages)


def parse_answer_table(ans_text: str):
    """Đọc bảng đáp án của đúng 1 chương theo từng cặp hàng Câu / Đáp án."""
    answer_map = {}
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in ans_text.splitlines() if ln.strip()]

    pending_nums = []
    mode = None

    for ln in lines:
        if re.fullmatch(r"Câu", ln, flags=re.IGNORECASE):
            if mode == "ans":
                pending_nums = []
            mode = "nums"
            continue

        if re.fullmatch(r"Đáp\s*án", ln, flags=re.IGNORECASE):
            mode = "ans"
            continue

        if re.match(r"^(CHƯƠNG|PHẦN)\b", ln, flags=re.IGNORECASE):
            break

        cleaned = ln.lstrip("|").strip()
        if mode == "nums" and re.fullmatch(r"\d{1,3}", cleaned):
            q_num = int(cleaned)
            if 1 <= q_num <= 200:
                pending_nums.append(q_num)
        elif mode == "ans" and re.fullmatch(r"[A-Da-d]", cleaned):
            ans_letter = cleaned.upper()
            for q_num in pending_nums:
                if q_num not in answer_map:
                    answer_map[q_num] = ans_letter
                    pending_nums.remove(q_num)
                    break

    return answer_map


def parse_chapter_block(block_text: str, chapter_num: int):
    ans_split = re.split(r"ĐÁP\s+ÁN\s+TRẮC\s+NGHIỆM[^\n]*", block_text, maxsplit=1, flags=re.IGNORECASE)
    q_part = ans_split[0]
    ans_part = ans_split[1] if len(ans_split) > 1 else ""

    answer_map = parse_answer_table(ans_part)

    raw_lines = [re.sub(r"\s+", " ", ln).strip() for ln in q_part.splitlines() if ln.strip()]
    q_lines = [ln for ln in raw_lines if not re.fullmatch(r"\d{1,3}", ln)]

    parsed_items = []
    current = None

    for ln in q_lines:
        q_start = re.match(r"^Câu\s+(\d+)\s*[.:)]\s*(.+)$", ln, flags=re.IGNORECASE)
        opt_match = re.match(r"^([A-Da-d])[.)]\s*(.+)$", ln)
        inline_ans = re.match(
            r"^(?:Đáp án|ĐA|Key|Ans)\s*[:=\-]\s*([A-Da-d])$",
            ln,
            flags=re.IGNORECASE,
        )

        if q_start:
            if current and current["options"]:
                parsed_items.append(current)
            q_num = int(q_start.group(1))
            current = {
                "chapter": chapter_num,
                "num": q_num,
                "question": q_start.group(2).strip(),
                "options": {},
                "answer": answer_map.get(q_num, ""),
            }
        elif current is not None and inline_ans:
            current["answer"] = inline_ans.group(1).upper()
        elif current is not None and opt_match:
            key = opt_match.group(1).upper()
            val = opt_match.group(2).strip()
            current["options"][key] = val
        elif current is not None:
            if not current["options"]:
                current["question"] += " " + ln
            else:
                last_key = list(current["options"].keys())[-1]
                current["options"][last_key] += " " + ln

    if current and current["options"]:
        parsed_items.append(current)

    valid = []
    for idx, q in enumerate(parsed_items, start=1):
        if q["answer"] in q["options"]:
            q["uid"] = f"c{chapter_num}_idx{idx}_q{q['num']}"
            valid.append(q)
    return valid


def parse_quiz_from_pdf_text(text: str):
    part_a_matches = list(re.finditer(r"PHẦN\s+A[\s.–\-]+TRẮC\s+NGHIỆM", text, flags=re.IGNORECASE))
    if len(part_a_matches) >= 2:
        start_a = part_a_matches[1].start()
    elif len(part_a_matches) == 1:
        start_a = part_a_matches[0].start()
    else:
        start_a = 0

    part_b_match = re.search(r"\n\s*PHẦN\s+B[\s.–\-]+", text[start_a:], flags=re.IGNORECASE)
    end_a = start_a + part_b_match.start() if part_b_match else len(text)
    part_a_text = text[start_a:end_a]

    chap_matches = list(re.finditer(r"^\s*CHƯƠNG\s+(\d+)\b", part_a_text, flags=re.IGNORECASE | re.MULTILINE))
    if not chap_matches:
        return parse_chapter_block(part_a_text, 1)

    all_questions = []
    for idx, m in enumerate(chap_matches):
        chap_num = int(m.group(1))
        s = m.start()
        e = chap_matches[idx + 1].start() if idx + 1 < len(chap_matches) else len(part_a_text)
        all_questions.extend(parse_chapter_block(part_a_text[s:e], chap_num))

    return all_questions


try:
    BASE_QUESTIONS = parse_quiz_from_pdf_text(extract_pdf_text(PDF_PATH))
except Exception as exc:
    BASE_QUESTIONS = []
    LOAD_ERROR = str(exc)
else:
    LOAD_ERROR = ""


class ChapterCycleManager:
    """Bốc ngẫu nhiên theo chương hoặc theo từng chương riêng lẻ và xoay vòng đủ câu."""

    def __init__(self, all_questions):
        self.all_by_chapter = defaultdict(list)
        for q in all_questions:
            self.all_by_chapter[q["chapter"]].append(q)
        self.chapters = sorted(self.all_by_chapter.keys())
        self.remaining_by_chapter = {}
        for ch in self.chapters:
            self._refill_chapter(ch)

    def _refill_chapter(self, ch):
        pool = list(self.all_by_chapter[ch])
        random.shuffle(pool)
        self.remaining_by_chapter[ch] = pool

    def _draw_from_chapter(self, ch, count):
        drawn = []
        while len(drawn) < count:
            if not self.remaining_by_chapter.get(ch):
                self._refill_chapter(ch)
            need = count - len(drawn)
            take = min(need, len(self.remaining_by_chapter[ch]))
            for _ in range(take):
                drawn.append(self.remaining_by_chapter[ch].pop())
        return drawn

    def draw_balanced_quiz(self, total_limit=QUESTIONS_PER_QUIZ):
        if not self.chapters:
            return []

        per_chap = total_limit // len(self.chapters)
        selected = []

        for ch in self.chapters:
            selected.extend(self._draw_from_chapter(ch, per_chap))

        idx = 0
        while len(selected) < total_limit:
            ch = self.chapters[idx % len(self.chapters)]
            selected.extend(self._draw_from_chapter(ch, 1))
            idx += 1

        random.shuffle(selected)
        return selected[:total_limit]

    def draw_single_chapter(self, ch):
        pool = self.all_by_chapter.get(ch, [])
        if not pool:
            return []
        drawn = self._draw_from_chapter(ch, len(pool))
        random.shuffle(drawn)
        return drawn


CYCLE_MANAGER = ChapterCycleManager(BASE_QUESTIONS)
AVAILABLE_CHAPTERS = CYCLE_MANAGER.chapters


def create_session(source_questions, student_name, shuffle=True, mode="balanced_50", chapter=None, custom_label=None):
    sid = uuid.uuid4().hex[:12]
    if mode == "balanced_50":
        picked = CYCLE_MANAGER.draw_balanced_quiz(QUESTIONS_PER_QUIZ)
        pool = [dict(q, options=dict(q["options"])) for q in picked]
        label = custom_label or f"Đề tổng hợp ({len(pool)} câu)"
    elif mode == "chapter" and chapter in CYCLE_MANAGER.all_by_chapter:
        picked = CYCLE_MANAGER.draw_single_chapter(chapter)
        pool = [dict(q, options=dict(q["options"])) for q in picked]
        label = custom_label or f"Chương {chapter} ({len(pool)} câu)"
    else:
        pool = [dict(q, options=dict(q["options"])) for q in source_questions]
        if shuffle:
            random.shuffle(pool)
        label = custom_label or f"Lượt ôn ({len(pool)} câu)"

    for idx, q in enumerate(pool, start=1):
        q["uid"] = f"item_{idx}_{q['chapter']}_{q['num']}"

    SESSIONS[sid] = {
        "questions": pool,
        "label": label,
        "mode": mode,
        "chapter": chapter,
        "student_name": student_name,
    }
    return sid


def build_score_table(results):
    """Tổng hợp bảng điểm dựa trên đúng các câu đã nộp/đã làm theo từng chương và tổng."""
    grouped = defaultdict(lambda: {"answered_total": 0, "correct": 0, "wrong": 0})
    for r in results:
        ch = r["chapter"]
        grouped[ch]["answered_total"] += 1
        if r["is_ok"]:
            grouped[ch]["correct"] += 1
        else:
            grouped[ch]["wrong"] += 1

    rows = []
    for ch in sorted(grouped.keys()):
        st = grouped[ch]
        t = st["answered_total"]
        pct = round((st["correct"] / t) * 100, 1) if t else 0.0
        pts = round((st["correct"] / t) * 10, 2) if t else 0.0
        rows.append(
            {
                "chapter": f"Chương {ch}",
                "total": t,
                "correct": st["correct"],
                "wrong": st["wrong"],
                "pct": pct,
                "score": pts,
            }
        )

    all_total = sum(x["total"] for x in rows)
    all_correct = sum(x["correct"] for x in rows)
    all_wrong = sum(x["wrong"] for x in rows)
    all_pct = round((all_correct / all_total) * 100, 1) if all_total else 0.0
    all_score = round((all_correct / all_total) * 10, 2) if all_total else 0.0

    summary_row = {
        "chapter": "Tổng đã làm",
        "total": all_total,
        "correct": all_correct,
        "wrong": all_wrong,
        "pct": all_pct,
        "score": all_score,
    }
    return rows, summary_row


def get_score_feedback(score: float):
    if score < 6:
        return {
            "type": "low",
            "text": "Em phải ôn và nhớ thật kĩ đáp án rồi mới chọn nhé",
        }
    if score >= 7:
        return {
            "type": "high",
            "text": "Chúc mừng em đã hoàn thành điểm và mục tiêu Anh đề ra, cố gắng thi thật tốt vào cho anh , mục tiêu A+ nhé",
        }
    return None


def append_score_to_csv(student_name, label, answered_total, correct, wrong_count, pct, score, feedback_text):
    """Lưu tự động từng lần nộp bài ra file CSV ngay trên máy chủ/máy người tạo đề."""
    file_exists = os.path.exists(SCORE_LOG_CSV)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = [
        now_str,
        student_name,
        label,
        answered_total,
        correct,
        wrong_count,
        pct,
        score,
        feedback_text,
    ]
    with open(SCORE_LOG_CSV, mode="a", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow([
                "Thời gian",
                "Họ và tên",
                "Phạm vi",
                "Đã làm",
                "Đúng",
                "Sai",
                "Tỷ lệ (%)",
                "Điểm/10",
                "Nhận xét",
            ])
        writer.writerow(row)


HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>💖 ÔN THI CỦA YÊU DẤU 💖</title>
  <link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>💖</text></svg>" />
  <style>
    :root {
      --bg: #f1f5f9;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #64748b;
      --border: #e2e8f0;
      --primary: #2563eb;
      --success: #16a34a;
      --success-bg: #f0fdf4;
      --danger: #dc2626;
      --danger-bg: #fef2f2;
      --amber: #d97706;
      --amber-bg: #fffbeb;
    }
    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      margin: 0;
      padding: 20px 14px 64px;
      line-height: 1.5;
    }
    .container {
      max-width: 860px;
      margin: 0 auto;
    }
    .header-card {
      background: linear-gradient(135deg, #1e3a8a 0%, #2563eb 100%);
      color: #fff;
      padding: 20px 24px;
      border-radius: 14px;
      margin-bottom: 14px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      box-shadow: 0 6px 20px rgba(37, 99, 235, 0.16);
    }
    .header-card h1 {
      margin: 0 0 4px;
      font-size: 21px;
      font-weight: 700;
    }
    .header-sub {
      margin: 0;
      font-size: 13.5px;
      opacity: 0.92;
    }
    .header-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    .btn-header {
      background: rgba(255, 255, 255, 0.16);
      color: #fff;
      border: 1px solid rgba(255, 255, 255, 0.35);
      padding: 8px 14px;
      border-radius: 9px;
      font-size: 13px;
      font-weight: 600;
      text-decoration: none;
      transition: background 0.15s ease;
    }
    .btn-header:hover {
      background: rgba(255, 255, 255, 0.26);
    }
    .login-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 26px 24px;
      max-width: 520px;
      margin: 24px auto;
      box-shadow: 0 6px 20px rgba(15, 23, 42, 0.06);
    }
    .login-card h2 {
      margin: 0 0 6px;
      font-size: 19px;
    }
    .login-desc {
      margin: 0 0 18px;
      color: var(--muted);
      font-size: 14px;
    }
    .input-name {
      width: 100%;
      padding: 12px 14px;
      border: 1px solid #cbd5e1;
      border-radius: 10px;
      font-size: 15px;
      margin-bottom: 14px;
      outline: none;
    }
    .input-name:focus {
      border-color: var(--primary);
      box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.15);
    }
    .chapter-bar {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 16px;
      margin-bottom: 18px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.03);
    }
    .chapter-label {
      font-size: 13px;
      font-weight: 700;
      color: var(--muted);
      margin-right: 4px;
    }
    .pill {
      text-decoration: none;
      font-size: 13px;
      font-weight: 600;
      padding: 6px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      color: var(--text);
      background: #f8fafc;
      transition: all 0.15s ease;
    }
    .pill:hover {
      border-color: #93c5fd;
      background: #eff6ff;
      color: var(--primary);
    }
    .pill.active {
      background: var(--primary);
      color: #fff;
      border-color: var(--primary);
    }
    .alert-unanswered {
      background: var(--amber-bg);
      border: 1px solid #fcd34d;
      border-left: 5px solid var(--amber);
      color: #78350f;
      padding: 14px 18px;
      border-radius: 12px;
      margin-bottom: 16px;
      font-size: 14px;
      font-weight: 600;
    }
    .feedback-banner {
      margin-top: 14px;
      padding: 14px 18px;
      border-radius: 12px;
      font-size: 15px;
      font-weight: 700;
    }
    .feedback-low {
      background: var(--danger-bg);
      border: 1px solid #fecaca;
      border-left: 5px solid var(--danger);
      color: #991b1b;
    }
    .feedback-high {
      background: var(--success-bg);
      border: 1px solid #bbf7d0;
      border-left: 5px solid var(--success);
      color: #166534;
    }
    .q-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px 20px;
      margin-bottom: 14px;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.03);
    }
    .q-card.missing-card {
      border-color: #f59e0b;
      background: #fffdf5;
    }
    .q-num {
      display: inline-block;
      font-size: 12px;
      font-weight: 700;
      color: var(--primary);
      background: #eff6ff;
      padding: 2px 9px;
      border-radius: 6px;
      margin-bottom: 8px;
    }
    .verdict-badge {
      display: inline-block;
      font-size: 12px;
      font-weight: 700;
      padding: 2px 10px;
      border-radius: 6px;
      margin-left: 6px;
    }
    .verdict-ok {
      color: #166534;
      background: #dcfce7;
    }
    .verdict-no {
      color: #991b1b;
      background: #fee2e2;
    }
    .missing-tag {
      display: inline-block;
      font-size: 12px;
      font-weight: 700;
      color: #92400e;
      background: #fef3c7;
      padding: 2px 9px;
      border-radius: 6px;
      margin-left: 6px;
    }
    .q-title {
      font-weight: 600;
      font-size: 15.5px;
      margin-bottom: 12px;
      color: var(--text);
    }
    .opt-item {
      display: flex;
      align-items: flex-start;
      gap: 10px;
      padding: 9px 12px;
      border: 1px solid var(--border);
      border-radius: 9px;
      margin-bottom: 8px;
      cursor: pointer;
      transition: background 0.15s ease, border-color 0.15s ease;
    }
    .opt-item:last-child { margin-bottom: 0; }
    .opt-item:hover {
      background: #f8fafc;
      border-color: #93c5fd;
    }
    .opt-item input[type="radio"] {
      margin-top: 3px;
      accent-color: var(--primary);
      cursor: pointer;
    }
    .opt-key {
      font-weight: 700;
      color: #1e293b;
      min-width: 18px;
    }
    .review-opt {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 10px;
      padding: 9px 12px;
      border: 1px solid var(--border);
      border-radius: 9px;
      margin-bottom: 8px;
      background: #fff;
    }
    .review-opt:last-child { margin-bottom: 0; }
    .review-opt-left {
      display: flex;
      align-items: flex-start;
      gap: 8px;
    }
    .review-opt.correct-opt {
      background: #dcfce7;
      border-color: #16a34a;
      color: #14532d;
      font-weight: 600;
    }
    .review-opt.wrong-picked-opt {
      background: #fee2e2;
      border-color: #dc2626;
      color: #7f1d1d;
      font-weight: 600;
    }
    .opt-mark {
      font-size: 12.5px;
      font-weight: 700;
      white-space: nowrap;
      padding: 2px 8px;
      border-radius: 6px;
    }
    .mark-correct {
      background: #16a34a;
      color: #fff;
    }
    .mark-wrong {
      background: #dc2626;
      color: #fff;
    }
    .btn {
      border: none;
      border-radius: 9px;
      padding: 11px 20px;
      font-size: 14.5px;
      font-weight: 600;
      cursor: pointer;
      text-decoration: none;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      transition: opacity 0.15s ease;
    }
    .btn:hover { opacity: 0.93; }
    .btn-green { background: var(--success); color: #fff; }
    .btn-blue { background: var(--primary); color: #fff; }
    .btn-amber { background: var(--amber); color: #fff; }
    .btn-dark { background: #1e293b; color: #fff; }
    .submit-bar {
      position: sticky;
      bottom: 14px;
      background: rgba(255, 255, 255, 0.96);
      backdrop-filter: blur(8px);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 18px;
      margin-top: 18px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      box-shadow: 0 8px 24px rgba(15, 23, 42, 0.1);
    }
    .summary-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 20px 22px;
      margin-bottom: 18px;
      box-shadow: 0 4px 14px rgba(15, 23, 42, 0.05);
    }
    .score-big {
      font-size: 24px;
      font-weight: 800;
      color: var(--primary);
      margin-bottom: 6px;
    }
    .table-wrap {
      width: 100%;
      overflow-x: auto;
      margin-top: 16px;
      border: 1px solid var(--border);
      border-radius: 10px;
    }
    table.score-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13.5px;
      min-width: 500px;
    }
    table.score-table th,
    table.score-table td {
      padding: 10px 12px;
      text-align: center;
      border-bottom: 1px solid var(--border);
    }
    table.score-table th:first-child,
    table.score-table td:first-child {
      text-align: left;
      font-weight: 600;
    }
    table.score-table thead th {
      background: #f8fafc;
      color: #334155;
      font-weight: 700;
    }
    table.score-table tr.total-row td {
      background: #eff6ff;
      font-weight: 700;
      color: #1e3a8a;
      border-bottom: none;
    }
    .actions {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      margin-top: 16px;
    }
    .ok-card {
      border-left: 5px solid var(--success);
      background: var(--success-bg);
    }
    .no-card {
      border-left: 5px solid var(--danger);
      background: var(--danger-bg);
    }
    .err {
      background: var(--danger-bg);
      border: 1px solid #fecaca;
      color: #991b1b;
      padding: 16px;
      border-radius: 12px;
    }
    @media (max-width: 600px) {
      .header-card h1 { font-size: 19px; }
      .submit-bar { flex-direction: column; align-items: stretch; }
      .btn { width: 100%; }
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="header-card">
      <div>
        <h1>💖 ÔN THI CỦA YÊU DẤU 💖</h1>
        <p class="header-sub">
          {% if student_name %}Người ôn: <b>{{ student_name }}</b> • {% endif %}
          {{ session_label if session_label else "Hệ thống luyện tập trắc nghiệm" }}
        </p>
      </div>
      {% if not load_error and not BASE_QUESTIONS_EMPTY and student_name %}
        <div class="header-actions">
          <a class="btn-header" href="/download_scores">Tải bảng điểm (.csv)</a>
          <a class="btn-header" href="/change_name">Đổi người ôn</a>
          <a class="btn-header" href="/restart?mode={{ current_mode or 'balanced_50' }}{% if current_chapter %}&chapter={{ current_chapter }}{% endif %}">Làm đề mới</a>
        </div>
      {% endif %}
    </div>

    {% if load_error %}
      <div class="err"><b>Lỗi tải đề:</b> {{ load_error }}</div>
    {% elif BASE_QUESTIONS_EMPTY %}
      <div class="err">Không tách được câu hỏi có đáp án từ file PDF. Hãy kiểm tra định dạng câu hỏi và đáp án trong file.</div>
    {% elif not student_name %}
      <div class="login-card">
        <h2>Điền họ tên để vào ôn thi</h2>
        <p class="login-desc">Nhập họ và tên rồi bấm <b>Vào ôn thi</b> để lưu lại điểm làm bài gửi về máy của bạn.</p>
        <form method="POST" action="/enter">
          <input
            class="input-name"
            type="text"
            name="student_name"
            placeholder="Ví dụ: Hải Yến"
            required
            autofocus
          />
          <button class="btn btn-blue" type="submit" style="width: 100%;">Vào ôn thi</button>
        </form>
      </div>
    {% else %}
      <div class="chapter-bar">
        <span class="chapter-label">Chọn chế độ:</span>
        <a class="pill {{ 'active' if current_mode == 'balanced_50' else '' }}" href="/start?mode=balanced_50">Đề 50 câu</a>
        {% for ch in available_chapters %}
          <a class="pill {{ 'active' if current_mode == 'chapter' and current_chapter == ch else '' }}" href="/start?mode=chapter&chapter={{ ch }}">
            Chương {{ ch }}
          </a>
        {% endfor %}
      </div>

      {% if not submitted %}
        {% if missing_count %}
          <div class="alert-unanswered" id="missing-banner">
            ⚠️ Còn <b>{{ missing_count }}</b> câu chưa làm! Hãy chọn đáp án cho các câu chưa làm bên dưới rồi bấm <b>Nộp bài &amp; Chấm điểm</b>.
          </div>
        {% endif %}

        <form method="POST" action="/submit/{{ sid }}">
          {% for q in questions %}
            {% set is_missing = missing_uids and (q.uid in missing_uids) %}
            {% set prev_picked = saved_picks.get(q.uid, '') if saved_picks else '' %}
            <div class="q-card {{ 'missing-card' if is_missing else '' }}" id="q_{{ loop.index }}">
              <span class="q-num">Câu {{ loop.index }} / {{ total }}</span>
              {% if is_missing %}
                <span class="missing-tag">Em chưa chọn đáp án , chọn đáp án mau cho Anhhh</span>
              {% endif %}
              <div class="q-title">{{ q.question }}</div>
              {% for k, v in q.options.items() %}
                <label class="opt-item">
                  <input type="radio" name="{{ q.uid }}" value="{{ k }}" autocomplete="off" {{ 'checked' if prev_picked == k else '' }} />
                  <span class="opt-key">{{ k }}.</span>
                  <span>{{ v }}</span>
                </label>
              {% endfor %}
            </div>
          {% endfor %}

          <div class="submit-bar">
            <span id="picked-counter" style="color: var(--muted); font-size: 13.5px;">Đã chọn: 0 / {{ total }} câu</span>
            <button class="btn btn-green" type="submit">Nộp bài &amp; Chấm điểm</button>
          </div>
        </form>
        <script>
          (function () {
            const total = {{ total }};
            const counter = document.getElementById("picked-counter");
            const form = document.querySelector("form");
            if (!form || !counter) return;
            function updateCount() {
              const checkedNames = new Set();
              form.querySelectorAll('input[type="radio"]:checked').forEach((el) => checkedNames.add(el.name));
              counter.textContent = "Đã chọn: " + checkedNames.size + " / " + total + " câu";
            }
            form.addEventListener("change", updateCount);
            updateCount();
            const firstMissing = document.querySelector(".missing-card");
            if (firstMissing) {
              firstMissing.scrollIntoView({ behavior: "smooth", block: "center" });
            }
          })();
        </script>
      {% else %}
        <div class="summary-card">
          <div class="score-big">Đúng {{ correct }} / {{ answered_total }} câu đã làm — Điểm: {{ score }}/10</div>
          <div style="color: var(--muted); font-size: 14px;">
            Người ôn: <b>{{ student_name }}</b> • Đã làm: <b>{{ answered_total }}</b> câu • Đúng: <b>{{ correct }}</b> • Sai: <b>{{ wrong_count }}</b>
          </div>
          <div style="color: var(--success); font-size: 13px; margin-top: 6px; font-weight: 600;">
            Đã lưu kết quả vào file <b>{{ score_log_csv }}</b> trên máy.
          </div>

          {% if feedback %}
            <div class="feedback-banner {{ 'feedback-low' if feedback.type == 'low' else 'feedback-high' }}">
              {{ "⚠️ " if feedback.type == "low" else "🎉 " }}{{ feedback.text }}
            </div>
          {% endif %}

          <div class="table-wrap">
            <table class="score-table">
              <thead>
                <tr>
                  <th>Phạm vi</th>
                  <th>Đã làm</th>
                  <th>Đúng</th>
                  <th>Sai</th>
                  <th>Tỷ lệ</th>
                  <th>Điểm/10</th>
                </tr>
              </thead>
              <tbody>
                {% for row in score_rows %}
                  <tr>
                    <td>{{ row.chapter }}</td>
                    <td>{{ row.total }}</td>
                    <td style="color: var(--success); font-weight: 700;">{{ row.correct }}</td>
                    <td style="color: var(--danger); font-weight: 700;">{{ row.wrong }}</td>
                    <td>{{ row.pct }}%</td>
                    <td><b>{{ row.score }}</b></td>
                  </tr>
                {% endfor %}
                <tr class="total-row">
                  <td>{{ summary_row.chapter }}</td>
                  <td>{{ summary_row.total }}</td>
                  <td>{{ summary_row.correct }}</td>
                  <td>{{ summary_row.wrong }}</td>
                  <td>{{ summary_row.pct }}%</td>
                  <td>{{ summary_row.score }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="actions">
            {% if wrong_count > 0 %}
              <a class="btn btn-amber" href="/retry_wrong/{{ sid }}">Chỉ ôn lại {{ wrong_count }} câu sai</a>
            {% endif %}
            <a class="btn btn-blue" href="/restart?mode={{ current_mode or 'balanced_50' }}{% if current_chapter %}&chapter={{ current_chapter }}{% endif %}">
              Làm đề mới
            </a>
            <a class="btn btn-dark" href="/download_scores">Tải file điểm (.csv)</a>
          </div>
        </div>

        {% for r in results %}
          <div class="q-card {{ 'ok-card' if r.is_ok else 'no-card' }}">
            <span class="q-num">Câu {{ loop.index }} / {{ answered_total }}</span>
            {% if r.is_ok %}
              <span class="verdict-badge verdict-ok">✓ Chọn đúng</span>
            {% else %}
              <span class="verdict-badge verdict-no">✗ Chọn sai</span>
            {% endif %}
            <div class="q-title">{{ r.question }}</div>

            {% for k, v in r.options.items() %}
              {% set is_right_opt = (k == r.answer) %}
              {% set is_user_picked = (k == r.picked) %}
              <div class="review-opt {{ 'correct-opt' if is_right_opt else ('wrong-picked-opt' if is_user_picked else '') }}">
                <div class="review-opt-left">
                  <span class="opt-key">{{ k }}.</span>
                  <span>{{ v }}</span>
                </div>
                {% if is_right_opt and is_user_picked %}
                  <span class="opt-mark mark-correct">✓ Đáp án đúng • Chọn đúng</span>
                {% elif is_right_opt %}
                  <span class="opt-mark mark-correct">✓ Đáp án đúng</span>
                {% elif is_user_picked %}
                  <span class="opt-mark mark-wrong">✗ Đã chọn sai</span>
                {% endif %}
              </div>
            {% endfor %}
          </div>
        {% endfor %}
      {% endif %}
    {% endif %}
  </div>
</body>
</html>
"""


@app.route("/", methods=["GET"])
def index():
    student_name = request.cookies.get("student_name", "").strip()
    if LOAD_ERROR or not BASE_QUESTIONS:
        return render_template_string(
            HTML_TEMPLATE,
            load_error=LOAD_ERROR,
            BASE_QUESTIONS_EMPTY=not bool(BASE_QUESTIONS),
            student_name=student_name,
            submitted=False,
            total=0,
            available_chapters=[],
            current_mode="balanced_50",
            current_chapter=None,
            session_label="",
            score_log_csv=SCORE_LOG_CSV,
        )
    if not student_name:
        return render_template_string(
            HTML_TEMPLATE,
            load_error="",
            BASE_QUESTIONS_EMPTY=False,
            student_name="",
            submitted=False,
            total=0,
            available_chapters=AVAILABLE_CHAPTERS,
            current_mode="balanced_50",
            current_chapter=None,
            session_label="",
            score_log_csv=SCORE_LOG_CSV,
        )
    sid = create_session(BASE_QUESTIONS, student_name=student_name, shuffle=True, mode="balanced_50")
    return redirect(url_for("take_quiz", sid=sid))


@app.route("/enter", methods=["POST"])
def enter_quiz():
    student_name = request.form.get("student_name", "").strip()
    if not student_name:
        return redirect(url_for("index"))
    sid = create_session(BASE_QUESTIONS, student_name=student_name, shuffle=True, mode="balanced_50")
    resp = make_response(redirect(url_for("take_quiz", sid=sid)))
    resp.set_cookie("student_name", student_name, max_age=60 * 60 * 24 * 30)
    return resp


@app.route("/change_name", methods=["GET"])
def change_name():
    resp = make_response(redirect(url_for("index")))
    resp.delete_cookie("student_name")
    return resp


@app.route("/download_scores", methods=["GET"])
def download_scores():
    if not os.path.exists(SCORE_LOG_CSV):
        with open(SCORE_LOG_CSV, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerow([
                "Thời gian",
                "Họ và tên",
                "Phạm vi",
                "Đã làm",
                "Đúng",
                "Sai",
                "Tỷ lệ (%)",
                "Điểm/10",
                "Nhận xét",
            ])
    with open(SCORE_LOG_CSV, "rb") as f:
        data = f.read()
    resp = make_response(data)
    resp.headers["Content-Type"] = "text/csv; charset=utf-8"
    resp.headers["Content-Disposition"] = f'attachment; filename="{SCORE_LOG_CSV}"'
    return resp


@app.route("/start", methods=["GET"])
def start_mode():
    student_name = request.cookies.get("student_name", "").strip()
    if not student_name:
        return redirect(url_for("index"))
    if LOAD_ERROR or not BASE_QUESTIONS:
        return redirect(url_for("index"))
    mode = request.args.get("mode", "balanced_50")
    chapter_raw = request.args.get("chapter")
    chapter = int(chapter_raw) if chapter_raw and chapter_raw.isdigit() else None

    if mode == "chapter" and chapter in CYCLE_MANAGER.all_by_chapter:
        sid = create_session(BASE_QUESTIONS, student_name=student_name, shuffle=True, mode="chapter", chapter=chapter)
    else:
        sid = create_session(BASE_QUESTIONS, student_name=student_name, shuffle=True, mode="balanced_50")
    return redirect(url_for("take_quiz", sid=sid))


@app.route("/quiz/<sid>", methods=["GET"])
def take_quiz(sid):
    sess = SESSIONS.get(sid)
    if sess is None:
        return redirect(url_for("index"))
    student_name = request.cookies.get("student_name", "").strip() or sess.get("student_name", "")
    if not student_name:
        return redirect(url_for("index"))
    questions = sess["questions"]
    return render_template_string(
        HTML_TEMPLATE,
        load_error="",
        BASE_QUESTIONS_EMPTY=False,
        student_name=student_name,
        submitted=False,
        sid=sid,
        questions=questions,
        total=len(questions),
        available_chapters=AVAILABLE_CHAPTERS,
        current_mode=sess.get("mode", "balanced_50"),
        current_chapter=sess.get("chapter"),
        session_label=sess.get("label", ""),
        missing_count=0,
        missing_uids=set(),
        saved_picks={},
        score_log_csv=SCORE_LOG_CSV,
    )


@app.route("/submit/<sid>", methods=["POST"])
def submit_quiz(sid):
    sess = SESSIONS.get(sid)
    if sess is None:
        return redirect(url_for("index"))
    student_name = request.cookies.get("student_name", "").strip() or sess.get("student_name", "Không rõ tên")

    questions = sess["questions"]
    saved_picks = {}
    missing_uids = set()

    for q in questions:
        picked = request.form.get(q["uid"], "").strip().upper()
        if picked:
            saved_picks[q["uid"]] = picked
        else:
            missing_uids.add(q["uid"])

    if missing_uids:
        return render_template_string(
            HTML_TEMPLATE,
            load_error="",
            BASE_QUESTIONS_EMPTY=False,
            student_name=student_name,
            submitted=False,
            sid=sid,
            questions=questions,
            total=len(questions),
            available_chapters=AVAILABLE_CHAPTERS,
            current_mode=sess.get("mode", "balanced_50"),
            current_chapter=sess.get("chapter"),
            session_label=sess.get("label", ""),
            missing_count=len(missing_uids),
            missing_uids=missing_uids,
            saved_picks=saved_picks,
            score_log_csv=SCORE_LOG_CSV,
        )

    results = []
    wrong_questions = []
    correct = 0

    for q in questions:
        picked = saved_picks[q["uid"]]
        is_ok = picked == q["answer"]
        if is_ok:
            correct += 1
        else:
            wrong_questions.append(q)

        results.append(
            {
                "chapter": q["chapter"],
                "question": q["question"],
                "options": q["options"],
                "picked": picked,
                "answer": q["answer"],
                "is_ok": is_ok,
            }
        )

    SESSIONS[f"{sid}_wrong"] = wrong_questions
    answered_total = len(results)
    wrong_count = len(wrong_questions)
    score = round((correct / answered_total) * 10, 2) if answered_total else 0
    pct = round((correct / answered_total) * 100, 1) if answered_total else 0.0
    score_rows, summary_row = build_score_table(results)
    feedback = get_score_feedback(score)

    append_score_to_csv(
        student_name=student_name,
        label=sess.get("label", ""),
        answered_total=answered_total,
        correct=correct,
        wrong_count=wrong_count,
        pct=pct,
        score=score,
        feedback_text=feedback["text"] if feedback else "",
    )

    return render_template_string(
        HTML_TEMPLATE,
        load_error="",
        BASE_QUESTIONS_EMPTY=False,
        student_name=student_name,
        submitted=True,
        sid=sid,
        results=results,
        correct=correct,
        wrong_count=wrong_count,
        answered_total=answered_total,
        total=answered_total,
        score=score,
        feedback=feedback,
        score_rows=score_rows,
        summary_row=summary_row,
        available_chapters=AVAILABLE_CHAPTERS,
        current_mode=sess.get("mode", "balanced_50"),
        current_chapter=sess.get("chapter"),
        session_label=sess.get("label", ""),
        score_log_csv=SCORE_LOG_CSV,
    )


@app.route("/retry_wrong/<sid>", methods=["GET"])
def retry_wrong(sid):
    wrong_questions = SESSIONS.get(f"{sid}_wrong")
    parent_sess = SESSIONS.get(sid, {})
    student_name = request.cookies.get("student_name", "").strip() or parent_sess.get("student_name", "")
    if not student_name:
        return redirect(url_for("index"))
    if not wrong_questions:
        return redirect(url_for("index"))
    new_sid = create_session(
        wrong_questions,
        student_name=student_name,
        shuffle=True,
        mode="wrong",
        chapter=parent_sess.get("chapter"),
    )
    return redirect(url_for("take_quiz", sid=new_sid))


@app.route("/restart", methods=["GET"])
def restart():
    student_name = request.cookies.get("student_name", "").strip()
    if not student_name:
        return redirect(url_for("index"))
    mode = request.args.get("mode", "balanced_50")
    chapter_raw = request.args.get("chapter")
    chapter = int(chapter_raw) if chapter_raw and chapter_raw.isdigit() else None
    if mode == "chapter" and chapter in CYCLE_MANAGER.all_by_chapter:
        new_sid = create_session(BASE_QUESTIONS, student_name=student_name, shuffle=True, mode="chapter", chapter=chapter)
    else:
        new_sid = create_session(BASE_QUESTIONS, student_name=student_name, shuffle=True, mode="balanced_50")
    return redirect(url_for("take_quiz", sid=new_sid))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    is_local = not any(os.environ.get(k) for k in ("RENDER", "RAILWAY_ENVIRONMENT", "DYNO"))
    app.run(
        host="0.0.0.0",
        port=port,
        debug=False,
        use_reloader=is_local,
    )