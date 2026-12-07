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
