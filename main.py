import asyncio
import re
import io
import uuid
import base64
from datetime import datetime, date
from pathlib import Path

import fitz
import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageOps
from fastapi import FastAPI, UploadFile, File, HTTPException, Form
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request
from starlette.concurrency import run_in_threadpool

app = FastAPI(title="봉봉 영수증 정리")
BASE = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")

DATE = re.compile(r"(20\d{2})\s*[.년/\-]\s*(\d{1,2})\s*[.월/\-]\s*(\d{1,2})")
DATE_KR = re.compile(r"(20\d{2})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")
DATE_SHORT = re.compile(r"(?<!\d)(\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})(?!\d)")
AMOUNT = re.compile(r"([\d,]+)\s*원\s*\(\s*카드\s*\)")

JOBS = {}
EXPENSE_JOBS = {}


# ---------------------------------------------------------------------
# 하이패스 PDF 추출 및 출력
# ---------------------------------------------------------------------

def extract_pdf(data: bytes):
    receipts = []
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ValueError("PDF 파일을 읽을 수 없습니다.") from exc

    with doc:
        for page in doc:
            rects = []
            for drawing in page.get_drawings():
                rect = drawing["rect"]
                if 120 < rect.width < 220 and 180 < rect.height < 290 and rect.height > rect.width:
                    duplicate = any(
                        abs(rect.x0 - old.x0) < 2 and abs(rect.y0 - old.y0) < 2
                        for old in rects
                    )
                    if not duplicate:
                        rects.append(rect)

            if not rects:
                raise ValueError(
                    "영수증 테두리를 찾지 못했습니다. "
                    "텍스트가 포함된 하이패스 홈페이지 PDF인지 확인해 주세요."
                )

            for rect in rects:
                text = page.get_text("text", clip=rect)
                match = DATE_KR.search(text) or DATE.search(text)
                if not match:
                    continue

                dt = datetime(*map(int, match.groups()))
                amount_match = AMOUNT.search(text)
                amount = (
                    int(amount_match.group(1).replace(",", ""))
                    if amount_match else 0
                )
                crop = fitz.Rect(
                    rect.x0 + 1, rect.y0 + 1,
                    rect.x1 - 1, rect.y1 - 1
                )
                pix = page.get_pixmap(
                    matrix=fitz.Matrix(3, 3),
                    clip=crop,
                    alpha=False
                )
                receipts.append({
                    "dt": dt,
                    "amount": amount,
                    "png": pix.tobytes("png"),
                    "page_width": page.rect.width,
                    "page_height": page.rect.height,
                })

    return receipts


def make_pdf(items, landscape=False):
    output = fitz.open()
    fontfile = str(BASE / "static" / "Lato-Light.ttf")
    font = fitz.Font(fontfile=fontfile)

    for start in range(0, len(items), 6):
        # 식대는 A4 가로, 하이패스와 주유는 A4 세로
        if landscape:
            width, height = 297 * 72 / 25.4, 210 * 72 / 25.4
        else:
            width, height = 210 * 72 / 25.4, 297 * 72 / 25.4

        page = output.new_page(width=width, height=height)
        margin = 5 * 72 / 25.4
        cell_width = (width - 2 * margin) / 3
        cell_height = (height - 2 * margin) / 2
        count = min(6, len(items) - start)

        for index in range(count):
            row, col = divmod(index, 3)
            x = margin + col * cell_width
            y = margin + row * cell_height
            page.draw_rect(
                fitz.Rect(x, y, x + cell_width, y + cell_height),
                width=0.55,
                color=(0, 0, 0)
            )
            page.draw_line(
                (x, y + 24), (x + cell_width, y + 24),
                width=0.55, color=(0, 0, 0)
            )

            item = items[start + index]
            label = f"{item['dt'].month}/{item['dt'].day}"
            text_width = font.text_length(label, fontsize=11)
            page.insert_text(
                (x + (cell_width - text_width) / 2, y + 16),
                label,
                fontname="DateLight",
                fontfile=fontfile,
                fontsize=11,
                color=(0, 0, 0)
            )
            image_box = fitz.Rect(
                x + 5, y + 29,
                x + cell_width - 5, y + cell_height - 5
            )
            page.insert_image(
                image_box,
                stream=item["png"],
                keep_proportion=True
            )

    result = output.tobytes(deflate=True)
    output.close()
    return result


# ---------------------------------------------------------------------
# 영수증 날짜 인식 및 컬러 스캔 보정
# ---------------------------------------------------------------------

def parse_date(text):
    cleaned = text.replace("O", "0").replace("o", "0")
    match = DATE_KR.search(cleaned) or DATE.search(cleaned)

    if match:
        try:
            return date(*map(int, match.groups()))
        except ValueError:
            pass

    match = DATE_SHORT.search(cleaned)
    if match:
        year, month, day = map(int, match.groups())
        try:
            return date(2000 + year, month, day)
        except ValueError:
            pass

    return None


def crop_receipt(image_bytes):
    array = np.frombuffer(image_bytes, np.uint8)
    image = cv2.imdecode(array, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("이미지 파일을 읽을 수 없습니다.")

    height, width = image.shape[:2]

    # 탐색 단계에서만 축소하고, 보정 결과는 원본 해상도에 적용합니다.
    ratio = min(1.0, 1200 / max(height, width))
    small = (
        cv2.resize(image, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)
        if ratio < 1 else image.copy()
    )

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 50, 150)
    edges = cv2.dilate(edges, None, iterations=2)
    contours, _ = cv2.findContours(
        edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )

    best = None
    best_area = 0
    min_area = small.shape[0] * small.shape[1] * 0.08

    for contour in contours:
        perimeter = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
        area = cv2.contourArea(contour)
        if len(approx) == 4 and area > best_area and area > min_area:
            best = approx.reshape(4, 2)
            best_area = area

    if best is not None:
        # 축소 이미지에서 찾은 네 모서리를 원본 좌표로 환산합니다.
        points = (best.astype("float32") / ratio)
        sums = points.sum(axis=1)
        diffs = np.diff(points, axis=1).reshape(-1)
        ordered = np.array([
            points[np.argmin(sums)],
            points[np.argmin(diffs)],
            points[np.argmax(sums)],
            points[np.argmax(diffs)],
        ], dtype="float32")

        top_left, top_right, bottom_right, bottom_left = ordered
        out_width = int(max(
            np.linalg.norm(bottom_right - bottom_left),
            np.linalg.norm(top_right - top_left)
        ))
        out_height = int(max(
            np.linalg.norm(top_right - bottom_right),
            np.linalg.norm(top_left - bottom_left)
        ))

        if out_width > 20 and out_height > 20:
            destination = np.array([
                [0, 0],
                [out_width - 1, 0],
                [out_width - 1, out_height - 1],
                [0, out_height - 1],
            ], dtype="float32")
            matrix = cv2.getPerspectiveTransform(ordered, destination)
            image = cv2.warpPerspective(
                image, matrix, (out_width, out_height),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE
            )

    # 회색조로 바꾸지 않고 컬러를 유지해 저장합니다.
    ok, encoded = cv2.imencode(
        ".jpg", image,
        [int(cv2.IMWRITE_JPEG_QUALITY), 88]
    )
    if not ok:
        raise ValueError("영수증 이미지를 변환하지 못했습니다.")
    return encoded.tobytes()


def image_to_receipt(data, filename):
    corrected = crop_receipt(data)
    pil_image = Image.open(io.BytesIO(corrected)).convert("RGB")

    # OCR에만 작은 회색조 이미지를 사용하고 PDF용 이미지는 컬러로 보존합니다.
    ocr_image = ImageOps.grayscale(pil_image)
    ocr_image.thumbnail((900, 900), Image.Resampling.LANCZOS)
    config = (
        "--oem 1 --psm 6 "
        "-c tessedit_char_whitelist=0123456789년월일./-:"
    )
    recognized_text = pytesseract.image_to_string(
        ocr_image, lang="kor+eng", config=config
    )
    found_date = parse_date(recognized_text)
    receipt_date = found_date or date.today()

    image_buffer = io.BytesIO()
    pil_image.save(image_buffer, format="JPEG", quality=88, optimize=False)

    return {
        "dt": datetime(
            receipt_date.year, receipt_date.month, receipt_date.day
        ),
        "png": image_buffer.getvalue(),
        "filename": filename,
        "recognized": found_date is not None,
    }


def pdf_to_receipts(data, filename):
    doc = fitz.open(stream=data, filetype="pdf")
    results = []
    try:
        for page in doc:
            pix = page.get_pixmap(
                matrix=fitz.Matrix(2, 2),
                alpha=False
            )
            results.append(
                image_to_receipt(pix.tobytes("png"), filename)
            )
    finally:
        doc.close()
    return results


def process_expense_file(data, filename, content_type):
    if filename.lower().endswith(".pdf"):
        return pdf_to_receipts(data, filename)
    if content_type and content_type.startswith("image/"):
        return [image_to_receipt(data, filename)]
    raise ValueError("PDF 또는 이미지 파일만 선택할 수 있어요.")


# ---------------------------------------------------------------------
# 웹 화면 및 하이패스 API
# ---------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(
        "index.html", {"request": request}
    )


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...)):
    items = []
    errors = []

    for file in files:
        filename = file.filename or "upload"
        if not filename.lower().endswith(".pdf"):
            errors.append(f"{filename}: PDF 파일이 아닙니다.")
            continue
        try:
            data = await file.read()
            items.extend(await run_in_threadpool(extract_pdf, data))
        except Exception as exc:
            errors.append(f"{filename}: {exc}")

    if not items:
        raise HTTPException(
            422,
            detail="\n".join(errors) or "영수증을 찾지 못했습니다."
        )

    items.sort(key=lambda item: item["dt"])
    job = uuid.uuid4().hex
    JOBS[job] = items

    return {
        "job": job,
        "count": len(items),
        "total": sum(item["amount"] for item in items),
        "receipts": [
            {
                "date": (
                    f"{item['dt'].year}-"
                    f"{item['dt'].month:02d}-"
                    f"{item['dt'].day:02d}"
                ),
                "time": item["dt"].strftime("%H:%M"),
                "amount": item["amount"],
            }
            for item in items
        ],
        "errors": errors,
    }


@app.get("/api/pdf/{job}")
async def pdf(job: str):
    if job not in JOBS:
        raise HTTPException(404, "작업이 만료되었거나 없습니다.")

    pdf_bytes = await run_in_threadpool(make_pdf, JOBS[job])
    return Response(
        pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                'attachment; filename="hipass_receipts.pdf"'
        },
    )


# ---------------------------------------------------------------------
# 식대 / 주유 영수증 API
# ---------------------------------------------------------------------

@app.post("/api/expense/upload")
async def expense_upload(
    category: str = Form(...),
    files: list[UploadFile] = File(...)
):
    if category not in ("meal", "fuel"):
        raise HTTPException(400, "분류가 올바르지 않습니다.")

    semaphore = asyncio.Semaphore(3)

    async def handle_file(file):
        filename = file.filename or "receipt"
        async with semaphore:
            try:
                data = await file.read()
                result = await run_in_threadpool(
                    process_expense_file,
                    data,
                    filename,
                    file.content_type,
                )
                return result, None
            except Exception as exc:
                return None, f"{filename}: {exc}"

    # 최대 3개 파일을 동시에 분석해 대기 시간을 줄입니다.
    results = await asyncio.gather(
        *(handle_file(file) for file in files)
    )

    items = []
    errors = []
    for file_items, error in results:
        if error:
            errors.append(error)
        elif file_items:
            items.extend(file_items)

    if not items:
        raise HTTPException(
            422,
            detail="\n".join(errors) or "영수증을 읽지 못했습니다."
        )

    job = uuid.uuid4().hex
    EXPENSE_JOBS[job] = {
        "category": category,
        "items": items,
    }

    return {
        "job": job,
        "count": len(items),
        "receipts": [
            {
                "index": index,
                "date": item["dt"].strftime("%Y-%m-%d"),
                "recognized": item["recognized"],
                "preview": (
                    "data:image/jpeg;base64,"
                    + base64.b64encode(item["png"]).decode()
                ),
            }
            for index, item in enumerate(items)
        ],
        "errors": errors,
    }


@app.post("/api/expense/date/{job}/{index}")
async def expense_date(job: str, index: int, payload: dict):
    if (
        job not in EXPENSE_JOBS
        or index < 0
        or index >= len(EXPENSE_JOBS[job]["items"])
    ):
        raise HTTPException(404, "영수증을 찾을 수 없습니다.")

    try:
        new_date = date.fromisoformat(payload.get("date", ""))
    except Exception:
        raise HTTPException(
            422, "날짜를 YYYY-MM-DD 형식으로 입력해 주세요."
        )

    EXPENSE_JOBS[job]["items"][index]["dt"] = datetime(
        new_date.year, new_date.month, new_date.day
    )
    return {"ok": True}


@app.delete("/api/expense/item/{job}/{index}")
async def expense_delete(job: str, index: int):
    if (
        job not in EXPENSE_JOBS
        or index < 0
        or index >= len(EXPENSE_JOBS[job]["items"])
    ):
        raise HTTPException(404, "영수증을 찾을 수 없습니다.")

    EXPENSE_JOBS[job]["items"].pop(index)
    return {"ok": True}


@app.get("/api/expense/pdf/{job}")
async def expense_pdf(job: str):
    if job not in EXPENSE_JOBS:
        raise HTTPException(404, "작업이 만료되었거나 없습니다.")

    items = sorted(
        EXPENSE_JOBS[job]["items"],
        key=lambda item: item["dt"]
    )
    if not items:
        raise HTTPException(422, "영수증을 한 장 이상 추가해 주세요.")

    category = EXPENSE_JOBS[job]["category"]
    filename = (
        "meal_receipts.pdf" if category == "meal"
        else "fuel_receipts.pdf"
    )

    # PDF 생성은 별도 스레드에서 실행해 서버 응답을 막지 않습니다.
    pdf_bytes = await run_in_threadpool(
        make_pdf, items, category == "meal"
    )
    return Response(
        pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"'
        },
    )


@app.get("/health")
async def health():
    return {"ok": True}
