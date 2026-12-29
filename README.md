# hipass--receipt-app[main.py](https://github.com/user-attachments/files/36954310/main.py)
import re, io, uuid
from datetime import datetime
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request
import fitz

app = FastAPI(title='하이패스 영수증 정리')
BASE = Path(__file__).resolve().parent
app.mount('/static', StaticFiles(directory=BASE/'static'), name='static')
templates = Jinja2Templates(directory=BASE/'templates')
DATE = re.compile(r'(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*(\d{1,2})\s*시\s*(\d{1,2})\s*분')
AMOUNT = re.compile(r'([\d,]+)\s*원\s*\(\s*카드\s*\)')
JOBS = {}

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
          # PDF 내부 텍스트에서 영수증 날짜가 안 잡히면 이미지/OCR형식일 수 있음
          raise ValueError('영수증 테두리를 찾지 못했습니다. 현재는 텍스트가 포함된 하이패스 홈페이지 PDF를 지원합니다.')
        for r in rects:
          txt=page.get_text('text', clip=r); m=DATE.search(txt)
          if not m: continue
          dt=datetime(*map(int,m.groups())); am=AMOUNT.search(txt)
          amount=int(am.group(1).replace(',','')) if am else 0
          crop=fitz.Rect(r.x0+1,r.y0+1,r.x1-1,r.y1-1)
          pix=page.get_pixmap(matrix=fitz.Matrix(3,3),clip=crop,alpha=False)
          receipts.append({'dt':dt,'amount':amount,'png':pix.tobytes('png'),'page_width':page.rect.width,'page_height':page.rect.height})
    return receipts

def make_pdf(items):
    out=fitz.open()
    fontfile=str(BASE/'static'/'Lato-Light.ttf')
    for start in range(0,len(items),6):
      # 결과 페이지 크기는 해당 묶음의 첫 영수증이 들어 있던 원본 PDF 페이지 크기를 따릅니다.
      W=items[start]['page_width']; H=items[start]['page_height']
      page=out.new_page(width=W,height=H); left=0; top=0; cw=W/3; ch=H/2
      count=min(6,len(items)-start)
      for j in range(count):
        row,col=divmod(j,3); x=left+col*cw; y=top+row*ch
        # 빈 셀은 생성하지 않고 실제 영수증이 있는 셀만 표시
        page.draw_rect(fitz.Rect(x,y,x+cw,y+ch),width=.55,color=(0,0,0))
        page.draw_line((x,y+24),(x+cw,y+24),width=.55,color=(0,0,0))
        item=items[start+j]; label=f"{item['dt'].month}/{item['dt'].day}"
        font=fitz.Font(fontfile=fontfile); tw=font.text_length(label,fontsize=11)
        page.insert_text((x+(cw-tw)/2,y+16),label,fontname='DateLight',fontfile=fontfile,fontsize=11,color=(0,0,0))
        box=fitz.Rect(x+5,y+29,x+cw-5,y+ch-5)
        page.insert_image(box,stream=item['png'],keep_proportion=True)
    return out.tobytes(deflate=True)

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
    items.sort(key=lambda x:x['dt'])
    job=uuid.uuid4().hex; JOBS[job]=items
    return {'job':job,'count':len(items),'total':sum(x['amount'] for x in items),'receipts':[{'date':f"{x['dt'].year}-{x['dt'].month:02d}-{x['dt'].day:02d}",'time':x['dt'].strftime('%H:%M'),'amount':x['amount']} for x in items],'errors':errors}

@app.get('/api/pdf/{job}')
async def pdf(job:str):
    if job not in JOBS: raise HTTPException(404,'작업이 만료되었거나 없습니다.')
    return Response(make_pdf(JOBS[job]),media_type='application/pdf',headers={'Content-Disposition':'attachment; filename="hipass_receipts.pdf"'})

@app.get('/health')
async def health(): return {'ok':True}
