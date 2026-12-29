import re, io, uuid, base64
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

app = FastAPI(title='봉봉 영수증 정리')
BASE = Path(__file__).resolve().parent
app.mount('/static', StaticFiles(directory=BASE/'static'), name='static')
templates = Jinja2Templates(directory=BASE/'templates')
DATE = re.compile(r'(20\d{2})\s*[.년/\-]\s*(\d{1,2})\s*[.월/\-]\s*(\d{1,2})')
DATE_KR = re.compile(r'(20\d{2})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일')
DATE_SHORT = re.compile(r'(?<!\d)(\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})(?!\d)')
TIME = re.compile(r'(\d{1,2})\s*[:시]\s*(\d{2})')
AMOUNT = re.compile(r'([\d,]+)\s*원\s*\(\s*카드\s*\)')
JOBS = {}
EXPENSE_JOBS = {}

# 기존 하이패스 PDF 추출 기능

def extract_pdf(data: bytes):
    receipts=[]
    try: doc=fitz.open(stream=data, filetype='pdf')
    except Exception as e: raise ValueError('PDF 파일을 읽을 수 없습니다.') from e
    with doc:
      for page in doc:
        rects=[]
        for drawing in page.get_drawings():
          r=drawing['rect']
          if 120 < r.width < 220 and 180 < r.height < 290 and r.height > r.width:
            if not any(abs(r.x0-q.x0)<2 and abs(r.y0-q.y0)<2 for q in rects): rects.append(r)
        if not rects:
          raise ValueError('영수증 테두리를 찾지 못했습니다. 텍스트가 포함된 하이패스 홈페이지 PDF인지 확인해 주세요.')
        for r in rects:
          txt=page.get_text('text', clip=r); m=DATE_KR.search(txt) or DATE.search(txt)
          if not m: continue
          dt=datetime(*map(int,m.groups())); am=AMOUNT.search(txt)
          amount=int(am.group(1).replace(',','')) if am else 0
          crop=fitz.Rect(r.x0+1,r.y0+1,r.x1-1,r.y1-1)
          pix=page.get_pixmap(matrix=fitz.Matrix(3,3),clip=crop,alpha=False)
          receipts.append({'dt':dt,'amount':amount,'png':pix.tobytes('png'),'page_width':page.rect.width,'page_height':page.rect.height})
    return receipts


def make_pdf(items, landscape=False):
    out=fitz.open(); fontfile=str(BASE/'static'/'Lato-Light.ttf'); font=fitz.Font(fontfile=fontfile)
    for start in range(0,len(items),6):
        # 식대는 A4 가로, 하이패스와 주유는 A4 세로
        W,H=(297*72/25.4,210*72/25.4) if landscape else (210*72/25.4,297*72/25.4)
        page=out.new_page(width=W,height=H); left=5*72/25.4; top=left
        cw=(W-2*left)/3; ch=(H-2*top)/2; count=min(6,len(items)-start)
        for j in range(count):
            row,col=divmod(j,3); x=left+col*cw; y=top+row*ch
            page.draw_rect(fitz.Rect(x,y,x+cw,y+ch),width=.55,color=(0,0,0))
            page.draw_line((x,y+24),(x+cw,y+24),width=.55,color=(0,0,0))
            item=items[start+j]; label=f"{item['dt'].month}/{item['dt'].day}"
            tw=font.text_length(label,fontsize=11)
            page.insert_text((x+(cw-tw)/2,y+16),label,fontname='DateLight',fontfile=fontfile,fontsize=11,color=(0,0,0))
            box=fitz.Rect(x+5,y+29,x+cw-5,y+ch-5)
            page.insert_image(box,stream=item['png'],keep_proportion=True)
    return out.tobytes(deflate=True)


def parse_date(text):
    cleaned=text.replace('O','0').replace('o','0')
    m=DATE_KR.search(cleaned) or DATE.search(cleaned)
    if m:
        try: return date(*map(int,m.groups()))
        except ValueError: pass
    m=DATE_SHORT.search(cleaned)
    if m:
        yy,mm,dd=map(int,m.groups()); yy += 2000
        try: return date(yy,mm,dd)
        except ValueError: pass
    return None


def crop_receipt(image_bytes):
    arr=np.frombuffer(image_bytes,np.uint8); image=cv2.imdecode(arr,cv2.IMREAD_COLOR)
    if image is None: raise ValueError('이미지 파일을 읽을 수 없습니다.')
    h,w=image.shape[:2]
    # 가장 큰 사각형 윤곽을 찾아 원근 보정. 못 찾으면 원본 전체를 사용.
    ratio=min(1.0,1200/max(h,w)); small=cv2.resize(image,None,fx=ratio,fy=ratio) if ratio<1 else image.copy()
    gray=cv2.cvtColor(small,cv2.COLOR_BGR2GRAY); blur=cv2.GaussianBlur(gray,(5,5),0)
    edges=cv2.Canny(blur,50,150); edges=cv2.dilate(edges,None,iterations=2)
    contours,_=cv2.findContours(edges,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    best=None; best_area=0
    for c in contours:
        peri=cv2.arcLength(c,True); approx=cv2.approxPolyDP(c,.02*peri,True)
        area=cv2.contourArea(c)
        if len(approx)==4 and area>best_area and area>small.shape[0]*small.shape[1]*.08:
            best=approx.reshape(4,2); best_area=area
    if best is not None:
        pts=best.astype('float32'); s=pts.sum(axis=1); d=np.diff(pts,axis=1).reshape(-1)
        ordered=np.array([pts[np.argmin(s)],pts[np.argmin(d)],pts[np.argmax(s)],pts[np.argmax(d)]],dtype='float32')
        tl,tr,br,bl=ordered
        width=max(np.linalg.norm(br-bl),np.linalg.norm(tr-tl)); height=max(np.linalg.norm(tr-br),np.linalg.norm(tl-bl))
        dst=np.array([[0,0],[width-1,0],[width-1,height-1],[0,height-1]],dtype='float32')
        M=cv2.getPerspectiveTransform(ordered,dst); small=cv2.warpPerspective(small,M,(int(width),int(height)))
    # 출력용 이미지는 JPEG로 보관해 PNG보다 PDF 생성·전송 부담을 줄입니다.
    ok,encoded=cv2.imencode('.jpg',small,[int(cv2.IMWRITE_JPEG_QUALITY),88])
    if not ok: raise ValueError('영수증 이미지를 변환하지 못했습니다.')
    return encoded.tobytes()


def image_to_receipt(data, filename):
    cropped=crop_receipt(data)
    pil=Image.open(io.BytesIO(cropped)).convert('RGB')
    # OCR은 출력 원본보다 작은 회색조 이미지로 실행해 인식 시간을 줄입니다.
    ocr=ImageOps.grayscale(pil)
    ocr.thumbnail((900,900),Image.Resampling.LANCZOS)
    config='--oem 1 --psm 6 -c tessedit_char_whitelist=0123456789년월일./-:'
    text=pytesseract.image_to_string(ocr,lang='kor+eng',config=config)
    found=parse_date(text)
    dt=found or date.today()
    jpg_io=io.BytesIO(); pil.save(jpg_io,format='JPEG',quality=88,optimize=False)
    return {'dt':datetime(dt.year,dt.month,dt.day),'png':jpg_io.getvalue(),'filename':filename,'recognized':found is not None}


def pdf_to_receipts(data, filename):
    doc=fitz.open(stream=data,filetype='pdf'); result=[]
    try:
      for page in doc:
        pix=page.get_pixmap(matrix=fitz.Matrix(2,2),alpha=False)
        result.append(image_to_receipt(pix.tobytes('png'),filename))
    finally: doc.close()
    return result


@app.get('/', response_class=HTMLResponse)
async def home(request: Request): return templates.TemplateResponse('index.html', {'request':request})

@app.post('/api/upload')
async def upload(files: list[UploadFile] = File(...)):
    items=[]; errors=[]
    for f in files:
      if not f.filename.lower().endswith('.pdf'):
        errors.append(f'{f.filename}: PDF 파일이 아닙니다.'); continue
      try: items.extend(extract_pdf(await f.read()))
      except Exception as e: errors.append(f'{f.filename}: {e}')
    if not items: raise HTTPException(422, detail='\n'.join(errors) or '영수증을 찾지 못했습니다.')
    items.sort(key=lambda x:x['dt']); job=uuid.uuid4().hex; JOBS[job]=items
    return {'job':job,'count':len(items),'total':sum(x['amount'] for x in items),'receipts':[{'date':f"{x['dt'].year}-{x['dt'].month:02d}-{x['dt'].day:02d}",'time':x['dt'].strftime('%H:%M'),'amount':x['amount']} for x in items],'errors':errors}

@app.get('/api/pdf/{job}')
async def pdf(job:str):
    if job not in JOBS: raise HTTPException(404,'작업이 만료되었거나 없습니다.')
    pdf_bytes=await run_in_threadpool(make_pdf,JOBS[job])
    return Response(pdf_bytes,media_type='application/pdf',headers={'Content-Disposition':'attachment; filename="hipass_receipts.pdf"'})

@app.post('/api/expense/upload')
async def expense_upload(category: str = Form(...), files: list[UploadFile] = File(...)):
    if category not in ('meal','fuel'): raise HTTPException(400,'분류가 올바르지 않습니다.')
    items=[]; errors=[]
    for f in files:
      try:
        data=await f.read(); name=f.filename or 'receipt'
        if name.lower().endswith('.pdf'): items.extend(pdf_to_receipts(data,name))
        elif f.content_type and f.content_type.startswith('image/'): items.append(image_to_receipt(data,name))
        else: errors.append(f'{name}: PDF 또는 이미지 파일만 선택할 수 있어요.')
      except Exception as e: errors.append(f'{f.filename}: {e}')
    if not items: raise HTTPException(422,detail='\n'.join(errors) or '영수증을 읽지 못했습니다.')
    job=uuid.uuid4().hex; EXPENSE_JOBS[job]={'category':category,'items':items}
    return {'job':job,'count':len(items),'receipts':[{'index':i,'date':x['dt'].strftime('%Y-%m-%d'),'recognized':x['recognized'],'preview':'data:image/jpeg;base64,'+base64.b64encode(x['png']).decode()} for i,x in enumerate(items)],'errors':errors}

@app.post('/api/expense/date/{job}/{index}')
async def expense_date(job:str,index:int,payload:dict):
    if job not in EXPENSE_JOBS or index<0 or index>=len(EXPENSE_JOBS[job]['items']): raise HTTPException(404,'영수증을 찾을 수 없습니다.')
    try: dt=date.fromisoformat(payload.get('date',''))
    except Exception: raise HTTPException(422,'날짜를 YYYY-MM-DD 형식으로 입력해 주세요.')
    EXPENSE_JOBS[job]['items'][index]['dt']=datetime(dt.year,dt.month,dt.day)
    return {'ok':True}

@app.delete('/api/expense/item/{job}/{index}')
async def expense_delete(job:str,index:int):
    if job not in EXPENSE_JOBS or index<0 or index>=len(EXPENSE_JOBS[job]['items']): raise HTTPException(404,'영수증을 찾을 수 없습니다.')
    EXPENSE_JOBS[job]['items'].pop(index)
    return {'ok':True}

@app.get('/api/expense/pdf/{job}')
async def expense_pdf(job:str):
    if job not in EXPENSE_JOBS: raise HTTPException(404,'작업이 만료되었거나 없습니다.')
    items=sorted(EXPENSE_JOBS[job]['items'],key=lambda x:x['dt'])
    if not items: raise HTTPException(422,'영수증을 한 장 이상 추가해 주세요.')
    category=EXPENSE_JOBS[job]['category']
    name='meal_receipts.pdf' if category=='meal' else 'fuel_receipts.pdf'
    # 큰 이미지 삽입 및 PDF 직렬화는 별도 스레드에서 처리해 서버 응답을 막지 않습니다.
    pdf_bytes=await run_in_threadpool(make_pdf,items,category=='meal')
    return Response(pdf_bytes,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="{name}"'})

@app.get('/health')
async def health(): return {'ok':True}
