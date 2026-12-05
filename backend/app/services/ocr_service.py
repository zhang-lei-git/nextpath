"""Optional Aliyun OCR adapter with a safe manual-entry fallback."""

import json
import re
from datetime import date
from dataclasses import dataclass
from unicodedata import normalize

from app.core.config import settings

SCORE_PARSER_VERSION = 5
ACADEMIC_SUBJECTS = ('chinese', 'math', 'english', 'physics', 'politics', 'history')
EXAM_TITLE = (
    r'(?:(?:20\d{2}年)?\d{1,2}月)?(?:初[一二三]|[七八九]年级)?(?:第?[一二三四五六七八九十\d]+次)?'
    r'(?:适应性\s*(?:练习|训练|考试|测试)|[一二三]模(?:考试)?|模考|月考|期中(?:考试)?|期末(?:考试)?|测验)'
    r'(?:[一二三四五六七八九十]+|[ \t\n]*\d{1,2}(?![\d.:/-]))?'
)


def exam_name_from_text(text: str) -> str:
    header = re.split(r'考试(?:时间|日期)|的成绩单|(?:^|\n)成绩单', text, maxsplit=1)[0]
    header = re.sub(r'(?:20\d{2}届)?[A-Za-z]?\d+班', ' ', header)
    header = re.sub(r'(?:\d{2,4}\s*[-–—至]\s*\d{2,4}\s*)?学年\s*(?:[上下]学期)?|[上下]学期', '', header)
    # The next line can hold the last digit of a wrapped title.
    header_match = re.search(EXAM_TITLE, header)
    if header_match:
        title = header_match.group()
    else:
        # Some layouts put a short exam label after the date. Prefer an
        # actual title above the card when present.
        match = re.search(EXAM_TITLE, re.split('的成绩单', text, maxsplit=1)[0])
        title = match.group() if match else ''
    return re.sub(r'\s+', '', title).replace('适应性练习', '适应性训练')


def score_ranks(text: str, total_match, above_labels):
    other_column = r'\s*(?:平均分|最高分|最低分)'
    class_rank = re.search(
        r'(?:班级\s*(?:排名|名次|位次)|班(?:级)?\s*第)\s*[：:]?\s*(?:第\s*)?'
        rf'(\d+)(?![\d.]|\s*排名|{other_column})|班(?:级)?\s*(\d+)\s*名',
        text,
    )
    grade_rank = re.search(r'年级\s*(?:(?:排名|名次|位次)\s*[：:]?\s*(?:第\s*)?(\d+)(?![\d.])|(?:第\s*)?(\d+)\s*名)', text)
    class_value = int(class_rank.group(1) or class_rank.group(2)) if class_rank else None
    grade_value = int(grade_rank.group(1) or grade_rank.group(2)) if grade_rank else None
    if not class_value:
        # Mobile cards may put one value above its label, or group the
        # rank and total values before both labels.
        rank_above_label = re.search(r'(?<![\d.])(\d+)\s*(?:名\s*)?班级\s*(?:排名|名次|位次)', text)
        rank_match = above_labels or rank_above_label
        if rank_match:
            class_value = int(rank_match.group(1))
    if not class_value and not grade_value and total_match:
        # OCR may omit empty cells and emit "562 排名 平均分 最高分".
        # Adjacent table headers do not establish which column owns 562.
        summary = text[total_match.end():]
        bare_rank = re.match(r'\s*(?:(?:总分)?(?:位次|名次|排名)\s*[：:]?\s*(?:第\s*)?(\d+)(?![\d.])|(?:第\s*)?(\d+)\s*(?:位次|名次|排名))', summary)
        if bare_rank and not re.match(other_column, summary[bare_rank.end():]):
            class_value = int(bare_rank.group(1) or bare_rank.group(2))
    return class_value or None, grade_value or None


@dataclass(frozen=True)
class OCRResult:
    text: str
    provider: str
    request_id: str | None = None


def is_configured() -> bool:
    return bool(settings.aliyun_ocr_access_key_id and settings.aliyun_ocr_access_key_secret)


def recognize_image(content: bytes) -> OCRResult:
    """Call Aliyun only when credentials exist; callers can fall back on errors."""
    if not is_configured():
        raise RuntimeError("阿里云 OCR 尚未配置")
    try:
        from alibabacloud_ocr_api20210707.client import Client
        from alibabacloud_ocr_api20210707.models import RecognizeGeneralRequest
        from alibabacloud_tea_openapi.models import Config
    except ImportError as exc:
        raise RuntimeError("服务器尚未安装阿里云 OCR SDK") from exc

    config = Config(
        access_key_id=settings.aliyun_ocr_access_key_id,
        access_key_secret=settings.aliyun_ocr_access_key_secret,
        endpoint=settings.aliyun_ocr_endpoint,
        connect_timeout=5000,
        read_timeout=20000,
    )
    client = Client(config)
    request = RecognizeGeneralRequest(body=content)
    response = client.recognize_general(request)
    body = getattr(response, "body", None)
    data = getattr(body, "data", None)
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            data = None
    text = data.get("content") if isinstance(data, dict) else getattr(data, "content", None)
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("阿里云 OCR 未返回文字")
    return OCRResult(text=text, provider="aliyun-general", request_id=getattr(body, 'request_id', None))


def parse_score_text(text: str, academic_subjects=ACADEMIC_SUBJECTS) -> dict:
    """Extract common score-sheet fields; every value remains parent-confirmable."""
    text = normalize('NFKC', text)
    labels = {
        "chinese": r"语文",
        "math": r"数学",
        "english": r"英语",
        "physics": r"物理",
        "politics": r"(?:道德与法治|道法|政治)",
        "history": r"历史",
        "chemistry": r"化学",
        "biology": r"生物",
        "geography": r"地理",
        "pe": r"(?<!含)(?<!入)(?<!计)体育(?:成绩)?",
    }
    scores: dict[str, float] = {}
    for key, label in labels.items():
        for match in re.finditer(rf"{label}\s*[：:]?\s*(\d+(?:\.\d+)?)", text):
            value = float(match.group(1))
            if key != 'pe' or value <= 60:
                scores[key] = value
                break
    pe_detected = "pe" in scores
    scores.setdefault("pe", 60.0)
    total_match = re.search(r"(?<![最均])总分\s*[：:]?\s*(\d+(?:\.\d+)?)", text)
    above_labels = re.search(r"(?<![\d.])(\d+)\s+(\d+(?:\.\d+)?)\s+班级\s*排名\s+总分", text)
    class_rank_value, grade_rank_value = score_ranks(text, total_match, above_labels)
    printed_total = total_match.group(1) if total_match else above_labels.group(2) if above_labels else None
    grade_size = re.search(r"年级\s*(?:共|总)?\s*(\d+)\s*人", text)
    date_match = re.search(r"考试(?:时间|日期)[\s：:]*(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})", text)
    exam_date = None
    if date_match:
        try:
            exam_date = date(*(int(part) for part in date_match.groups()))
        except ValueError:
            pass
    # Only a complete academic set can provide a candidate total when the
    # screenshot does not explicitly name its total.
    complete = bool(academic_subjects) and all(key in scores for key in academic_subjects)
    excludes_pe = bool(re.search(r'(?:不含|未含|不包含|未包含|不计|未计入)\s*体育|学科总分|文化(?:课)?总分', text))
    includes_pe = bool(re.search(r'(?<!不)(?<!未)(?:已含|含|包含|含有|已计入)\s*体育', text)) and not excludes_pe
    pe_mode = not excludes_pe and (includes_pe or pe_detected)
    full_mark_match = re.search(r"(?:总分满分|考试满分|总满分|(?<![一-龥])满分)\s*[：:]?\s*(\d+(?:\.\d+)?)\s*分?", text)
    parsed = {
        "name": exam_name_from_text(text),
        "total_score": float(printed_total) if printed_total is not None else round(sum(scores[key] for key in academic_subjects) + (scores['pe'] if pe_mode else 0), 2) if complete else 0,
        "score_includes_pe": pe_mode,
        "pe_confirmation_required": False,
        "scores": scores,
        "physical_score": scores["pe"],
        "pe_detected": pe_detected,
        "total_from_subjects": complete and printed_total is None,
        "total_detected": printed_total is not None,
        "class_rank": class_rank_value,
        "grade_rank": grade_rank_value,
        "grade_size": int(grade_size.group(1)) if grade_size else None,
    }
    if full_mark_match and 0 < float(full_mark_match.group(1)) <= 1000:
        parsed["total_full_mark"] = float(full_mark_match.group(1))
    if exam_date:
        parsed["exam_date"] = exam_date
    return parsed
