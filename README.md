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
