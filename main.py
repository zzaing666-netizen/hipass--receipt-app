
    items=[]; errors=[]
    for (data,name,ctype),result in zip(payloads,results):
        if isinstance(result,BaseException):
            errors.append(f'{name}: {result}')
        else:
            items.extend(result)

    if not items:
        raise HTTPException(422,detail='\\n'.join(errors) or '영수증을 읽지 못했습니다.')
    job=uuid.uuid4().hex
    EXPENSE_JOBS[job]={'category':category,'items':items}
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
