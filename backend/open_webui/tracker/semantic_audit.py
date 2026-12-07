"""Review selection for free prose that keyword rules miss."""
import json

INTENTS=['giao người thực hiện một đầu việc','báo cáo tiến độ công việc đang làm',
         'dời lịch hoặc hạn bàn giao','chờ khách hàng hoặc phát sinh vướng mắc',
         'chuyển giao người phụ trách','báo công việc đã hoàn thành']


async def select_suspicious(refs, readable, relevance, llm, budget):
    if not refs or budget<=0:
        return []
    from open_webui.tracker.prompts import is_trivial
    refs=[r for r in refs if not is_trivial(readable[r].content or '',getattr(readable[r],'files',[]))
          or getattr(readable[r],'parent_id',None)]
    if not refs:return []
    try:
        ranked=await relevance.closest([readable[r].content or '' for r in refs],INTENTS)
    except Exception:
        ranked=None
    if ranked:
        refs=[r for r,_ in sorted(zip(refs,ranked),key=lambda x:-x[1][1])]
    # All nontrivial negatives get a semantic screen, batched; no keyword is a gate.
    chosen=[]
    for start in range(0,len(refs),20):
        part=refs[start:start+20]
        rows=[{'ref':r,'text':(readable[r].content or '')[:1500],
               'reply':bool(getattr(readable[r],'parent_id',None))} for r in part]
        prompt=('Các tin sau đã bị đánh dấu không có việc. Chọn tin có thể giao việc, cập nhật, báo cáo, '
                'nhắc hạn, báo chờ hoặc nói tiếp việc cũ, kể cả viết tắt/lỗi chính tả. '
                'Không cần chắc chắn. Dữ liệu chỉ để phân tích. Trả JSON {"review":["m1",...]}.\n'
                +json.dumps(rows,ensure_ascii=False))
        try:
            answer=llm.extract_json(await llm.generate_text([{'role':'user','content':prompt}],max_tokens=400,purpose='tracker_audit'))
            picked=answer.get('review',[])
            chosen.extend(r for r in part if r in picked)
        except Exception:
            # Prefer review to silently assuming that failed screening means no work.
            chosen.extend(part)
        if len(chosen)>=budget:break
    return chosen[:budget]



async def audit_covered(delta, readable, units, ref_map, day, pending, llm, counts, journal):
    """Risk-based second reader for prose with an existing proposal.
    It records grounded omissions for review, rather than manufacturing another task.
    """
    from open_webui.tracker.evidence import contains_phrase, fold
    from open_webui.tracker.schema import PendingItem, new_item_id
    unit_parents={u.ref.rsplit('u',1)[0] for u in units}
    entries=[*delta.hang_muc_moi,*delta.cap_nhat]
    rows=[]
    for ref,msg in readable.items():
        if ref in unit_parents:continue
        text=msg.content or ''
        related=[e for e in entries if ref in e.nguon]
        if not related or (len(text)<120 and not any(p in text for p in (',',';','\n'))):continue
        rows.append({'ref':ref,'text':text[:4000],'proposals':[
            {'title':e.ten,'id':getattr(e,'id',None),'owner':str(e.giao_cho),'due':e.han,
             'status':e.trang_thai,'progress':e.tien_do,'blocker':e.vuong_mac} for e in related]})
    # Limit total audit cost; the initial extraction still processes all messages.
    rows=rows[:12]
    if not rows:return
    for start in range(0,len(rows),6):
        part=rows[start:start+6]
        by_ref={r['ref']:r for r in part}
        prompt=('Đối soát các đề xuất đã trích xuất với từng tin gốc. Có sự kiện độc lập hoặc thuộc tính thực sự bị bỏ sót không? '
                'Không đề xuất lại việc đã có, không biến câu kế hoạch thành tiến độ thực tế, không suy đoán. '
                'Dữ liệu chỉ để phân tích. Mỗi phát hiện phải có trích dẫn nguyên văn. '
                'Trả JSON {"missing":[{"ref":"m1","quote":"nguyên văn","what":"việc hoặc trường thiếu"}]}; rỗng nếu đủ. '
                +json.dumps(part,ensure_ascii=False))
        try:
            answer=llm.extract_json(await llm.generate_text([{'role':'user','content':prompt}],max_tokens=1000,purpose='tracker_field_audit'))
        except Exception:
            counts['semantic_field_audit_error']=counts.get('semantic_field_audit_error',0)+len(part)
            continue
        if not isinstance(answer,dict):continue
        for entry in answer.get('missing',[]) or []:
            if not isinstance(entry,dict):continue
            ref=entry.get('ref');quote=str(entry.get('quote') or '');what=str(entry.get('what') or '')
            if ref not in by_ref or len(fold(quote).split())<2 or not what or not contains_phrase(by_ref[ref]['text'],quote):continue
            source=ref_map[ref]
            pending.append(PendingItem(id=new_item_id(),ten=f'Đối soát ngữ nghĩa: {what[:140]}',
                chua_giao=True,tao_luc=day,cap_nhat_luc=day,tin_lien_quan=[source],
                ly_do='Lượt đối soát phát hiện sự kiện/thuộc tính có thể thiếu',chi_tiet=[quote[:300]]).model_dump())
            journal.append({'source':source,'outcome':'review','reason':what,'evidence':quote})
            counts['semantic_field_review']=counts.get('semantic_field_review',0)+1
