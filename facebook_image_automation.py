#!/usr/bin/env python3
"""Independent Facebook photo-post worker. Does not modify Shorts generation/publishing."""
import os, json, re, io, time, hashlib, textwrap
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
import requests, gspread
from PIL import Image, ImageDraw, ImageFont
from google.oauth2.service_account import Credentials

SHEET_ID=os.environ["SHEET_ID"]
CREDS=json.loads(os.environ["GOOGLE_CREDENTIALS"])
FB_PAGE_ID=os.environ["FB_PAGE_ID"]
FB_TOKEN=os.environ["FB_PAGE_ACCESS_TOKEN"]
GEMINI=os.environ.get("GEMINI_API_KEY","")
MODEL=os.environ.get("IMAGE_TEXT_MODEL","gemini-3.1-flash-lite")
API="https://graph.facebook.com/v21.0"
# Ignore historical Reels; only schedule posts published after this feature was activated.
ACTIVATION_UTC=datetime(2026,12,16,4,1,tzinfo=timezone.utc)
QUEUE="Image_Queue"
REGISTRY="Image_Publication_Registry"
QH=["Task ID","Source Row","Post ID","Post Title","Voiceover Script","Post URL","Reel Published At","Image Number","Scheduled At UTC","Status","Image SHA256","Facebook Photo ID","Facebook Post ID","Caption","Attempt Count","Last Error","Card JSON","Telegram Message ID","Preview Sent At UTC","Facebook Reel URL"]
RH=["Image SHA256","Task ID","Source Row","Image Number","Facebook Post ID","Published At UTC","Duplicate Check"]
SCOPES=["https://www.googleapis.com/auth/spreadsheets","https://www.googleapis.com/auth/drive"]

def utcnow(): return datetime.now(timezone.utc)
def parse_dt(v):
    if isinstance(v,datetime):
        return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)
    s=str(v or "").strip().replace(" UTC","")
    for fmt in ("%Y-%m-%d %H:%M:%S","%Y-%m-%d %H:%M"):
        try: return datetime.strptime(s,fmt).replace(tzinfo=timezone.utc)
        except ValueError: pass
    try:
        d=datetime.fromisoformat(s.replace("Z","+00:00"))
        return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)
    except Exception: return None

# Bangladesh scheduling uses UTC+06:00. Four preferred offsets per Reel are
# globally balanced so posts from the morning and evening Reels do not collide.
BD_TZ=timezone(timedelta(hours=6))
IMAGE_OFFSETS_HOURS=(2,5,8,11)
MIN_IMAGE_GAP=timedelta(hours=2,minutes=30)

def connect():
    c=Credentials.from_service_account_info(CREDS,scopes=SCOPES)
    return gspread.authorize(c).open_by_key(SHEET_ID)

def ensure_ws(ss,name,headers):
    try: ws=ss.worksheet(name)
    except gspread.WorksheetNotFound: ws=ss.add_worksheet(title=name,rows=1000,cols=len(headers))
    first=ws.row_values(1)
    if not first: ws.append_row(headers)
    elif first[:len(headers)]!=headers:
        if first == headers[:len(first)]:
            ws.update(range_name=f"A1:{gspread.utils.rowcol_to_a1(1,len(headers))}", values=[headers])
        else: raise RuntimeError(f"{name} header mismatch; refusing to overwrite existing columns")
    return ws

def values(ws):
    rows=ws.get_all_values()
    if not rows: return []
    return [dict(zip(rows[0],r+[""]*(len(rows[0])-len(r)))) for r in rows[1:]]

def update_row(ws,row,record,headers):
    ws.update(range_name=f"A{row}:{gspread.utils.rowcol_to_a1(row,len(headers))}",values=[[record.get(h,"") for h in headers]],value_input_option="USER_ENTERED")

def avoid_reel_windows(candidate):
    """Keep image posts clear of the two expected Reel windows plus 30m buffer."""
    while True:
        local=candidate.astimezone(BD_TZ)
        minute_of_day=local.hour*60+local.minute
        if 9*60+30 <= minute_of_day < 12*60+30:
            local=local.replace(hour=12,minute=30,second=0,microsecond=0)
        elif 18*60+30 <= minute_of_day < 21*60+30:
            local=local.replace(hour=21,minute=30,second=0,microsecond=0)
        else:
            return local.astimezone(timezone.utc)

def plan_approved_queue(q,reg):
    """Recalculate approved tasks into one 24-hour, Bangladesh-time-aware queue."""
    rows=values(q)
    # Registry provides actual completed-publication times.
    completed=[parse_dt(x.get("Published At UTC")) for x in values(reg)]
    completed=[x for x in completed if x]
    cursor=max(completed)+MIN_IMAGE_GAP if completed else None
    approved=[]
    for row_no,item in enumerate(rows,start=2):
        if item.get("Status")!="APPROVED": continue
        reel_at=parse_dt(item.get("Reel Published At"))
        image_no=int(item.get("Image Number") or 1)
        if not reel_at: continue
        offset=IMAGE_OFFSETS_HOURS[min(max(image_no-1,0),3)]
        preferred=(reel_at.astimezone(BD_TZ)+timedelta(hours=offset)).astimezone(timezone.utc)
        approved.append((preferred,reel_at,image_no,row_no,item))
    approved.sort(key=lambda x:(x[0],x[1],x[2]))
    for preferred,reel_at,image_no,row_no,item in approved:
        scheduled=preferred if cursor is None or preferred>cursor else cursor
        scheduled=avoid_reel_windows(scheduled)
        item["Scheduled At UTC"]=scheduled.astimezone(timezone.utc).isoformat()
        update_row(q,row_no,item,QH)
        cursor=scheduled+MIN_IMAGE_GAP
    print(f"Global queue planned: {len(approved)} approved images; minimum gap {MIN_IMAGE_GAP}.")

def recover_missing_previews(q):
    """Resend previews for queued tasks whose earlier Telegram send failed."""
    for row_no,item in enumerate(values(q),start=2):
        if item.get("Status")!="PENDING_APPROVAL" or item.get("Telegram Message ID"):
            continue
        try:
            card=json.loads(item.get("Card JSON") or "{}")
            if not card: continue
            image=render(card,int(item.get("Image Number") or 1))
            message_id=telegram_preview(image,item.get("Task ID",""),item.get("Post Title",""),row_no)
            item["Telegram Message ID"]=message_id
            item["Preview Sent At UTC"]=utcnow().isoformat()
            item["Last Error"]=""
            update_row(q,row_no,item,QH)
        except Exception as e:
            item["Last Error"]="Telegram preview retry: "+str(e)[:800]
            update_row(q,row_no,item,QH)
            print("Preview retry failed for",item.get("Task ID"),e)

def generate_cards(title,script,article):
    if not GEMINI: raise RuntimeError("GEMINI_API_KEY missing")
    prompt=("বাংলাদেশি পাঠকের জন্য Home BD Info-এর ৪টি পৃথক, তথ্যনির্ভর Facebook infographic card-এর কনটেন্ট তৈরি করো। "
      "শুধু নিচের উৎসের তথ্য ব্যবহার করবে; নতুন ফি/তারিখ/আইনি দাবি বানাবে না। চারটি কার্ডের angle আলাদা হবে, পুনরাবৃত্তি নয়। "
      "প্রতিটিতে heading (সর্বোচ্চ ৮ শব্দ), body (২-৩টি ছোট বাক্য), caption (একটি ছোট বাংলা বাক্য) থাকবে। "
      "ছবিতে কোনো URL, ওয়েবসাইট ঠিকানা বা পোস্ট লিংক থাকবে না। JSON: {\"cards\":[{\"heading\":\"\",\"body\":\"\",\"caption\":\"\"}]}\n"
      f"শিরোনাম: {title}\nভয়েসওভার: {script[:5000]}\nব্লগ পোস্টের লেখা: {article[:9000]}")
    r=requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
      params={"key":GEMINI},json={"contents":[{"parts":[{"text":prompt}]}],
      "generationConfig":{"responseMimeType":"application/json","temperature":0.35}},timeout=90)
    r.raise_for_status()
    raw=r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw=re.sub(r"^\x60{3}(?:json)?|\x60{3}$","",raw).strip()
    data=json.loads(raw); cards=data.get("cards",[])
    if len(cards)!=4: raise RuntimeError("Gemini did not return exactly four cards")
    return cards

def article_text(url):
    try:
        from bs4 import BeautifulSoup
        r=requests.get(url,headers={"User-Agent":"Mozilla/5.0"},timeout=25); r.raise_for_status()
        soup=BeautifulSoup(r.text,"html.parser")
        for x in soup(["script","style","nav","footer","header","aside"]): x.decompose()
        node=soup.select_one("article") or soup.select_one(".post-body") or soup.body
        return re.sub(r"\s+"," ",node.get_text(" ",strip=True))[:12000] if node else ""
    except Exception as e:
        print("Article fetch warning:",e); return ""

def font(size,bold=False):
    paths=(["/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf","/usr/share/fonts/truetype/noto/NotoSansBengali-SemiBold.ttf"] if bold else ["/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf","/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf"])
    for p in paths:
        if os.path.exists(p): return ImageFont.truetype(p,size)
    return ImageFont.load_default()

def draw_bn(draw,xy,txt,f,fill,anchor=None):
    try: draw.text(xy,txt,font=f,fill=fill,anchor=anchor,direction="ltr",language="bn")
    except Exception: draw.text(xy,txt,font=f,fill=fill,anchor=anchor)

def _wrap_bn(draw,text,f,max_width):
    words=str(text or "").split()
    lines=[]; current=""
    for word in words:
        trial=(current+" "+word).strip()
        try:
            width=draw.textbbox((0,0),trial,font=f,direction="ltr",language="bn")[2]
        except Exception:
            width=draw.textbbox((0,0),trial,font=f)[2]
        if width>max_width and current:
            lines.append(current); current=word
        else:
            current=trial
    if current: lines.append(current)
    return lines

def render(card,number,logo_path="logo.png"):
    """Render a polished Bengali infographic using vector decoration, not glyph icons."""
    W,H=1080,1350
    palettes=[
        ((7,35,51),(10,91,75),(244,184,48)),
        ((17,37,63),(72,43,54),(242,177,63)),
        ((8,53,61),(52,82,45),(238,190,70)),
        ((31,35,65),(68,43,91),(240,184,75))
    ]
    top,bottom,accent=palettes[(int(number)-1)%len(palettes)]
    im=Image.new("RGB",(W,H),top); px=im.load()
    for y in range(H):
        t=y/(H-1)
        col=tuple(int(top[i]*(1-t)+bottom[i]*t) for i in range(3))
        for x in range(W): px[x,y]=col
    d=ImageDraw.Draw(im)

    # Quiet geometric background details.
    d.ellipse((820,-170,1190,200),outline=tuple(min(255,c+18) for c in accent),width=5)
    d.ellipse((-170,1000,180,1330),outline=(42,112,98),width=5)
    d.rounded_rectangle((42,42,1038,1308),radius=46,outline=accent,width=4)

    # Brand header: no emoji or unsupported Unicode symbols.
    d.rounded_rectangle((78,78,1002,190),radius=28,fill=(249,193,59))
    # Use a crisp vector brand mark so tiny raster text or unsupported glyphs cannot appear.
    d.ellipse((104,95,180,171),fill=(8,74,65))
    d.line((121,132,142,113,163,132),fill=(255,255,255),width=6)
    d.line((127,130,127,157,157,157,157,130),fill=(255,255,255),width=5)
    d.rectangle((138,139,147,157),fill=(249,193,59))
    draw_bn(d,(205,135),"HOME BD INFO",font(39,True),(8,38,48),anchor="lm")
    d.rounded_rectangle((785,105,970,163),radius=18,fill=(8,67,61))
    draw_bn(d,(877,134),f"কার্ড {int(number)} / ৪",font(24,True),(255,255,255),anchor="mm")

    heading=str(card.get("heading","গুরুত্বপূর্ণ তথ্য")).strip()
    body=str(card.get("body","")).strip()
    # Short eyebrow label gives the headline a clear hierarchy.
    draw_bn(d,(105,255),"জেনে নিন",font(27,True),accent)
    hf=font(59,True)
    hlines=_wrap_bn(d,heading,hf,865)
    if len(hlines)>2:
        hf=font(51,True); hlines=_wrap_bn(d,heading,hf,865)
    y=315
    for line in hlines[:2]:
        draw_bn(d,(105,y),line,hf,(255,225,151)); y+=78
    d.rounded_rectangle((105,y+5,250,y+13),radius=4,fill=accent)

    # Separate information into readable blocks. Bullets are drawn as circles,
    # avoiding missing-glyph squares from Unicode icon characters.
    panel_top=y+55
    d.rounded_rectangle((78,panel_top,1002,1080),radius=34,fill=(246,248,243))
    sentences=[s.strip() for s in re.split(r"(?<=[।!?])\\s+",body) if s.strip()]
    if not sentences: sentences=[body or "বিস্তারিত তথ্য শিগগিরই জানানো হবে।"]
    if len(sentences)>3:
        sentences=[" ".join(sentences[:2])]+sentences[2:3]
    available=1080-panel_top-55
    base_size=43 if len(sentences)<=2 else 39
    bf=font(base_size,False)
    wrapped=[_wrap_bn(d,s,bf,760) for s in sentences]
    total=sum(max(1,len(lines))*62+26 for lines in wrapped)
    if total>available:
        bf=font(36,False)
        wrapped=[_wrap_bn(d,s,bf,760) for s in sentences]
        total=sum(max(1,len(lines))*54+22 for lines in wrapped)
    gap=max(18,(available-total)//max(1,len(sentences)+1))
    line_height=62 if base_size==43 else 54
    cy=panel_top+gap
    for lines in wrapped:
        d.ellipse((125,cy+17,145,cy+37),fill=accent)
        for line in lines:
            draw_bn(d,(170,cy),line,bf,(24,48,55))
            cy+=line_height
        cy+=22

    # Footer slogan uses plain Bengali text; separator is a drawn line, not a font glyph.
    d.rounded_rectangle((120,1150,960,1240),radius=25,fill=(249,193,59))
    draw_bn(d,(510,1195),"তথ্য জানুন",font(30,True),(8,38,48),anchor="rm")
    d.line((540,1172,540,1218),fill=(8,80,70),width=3)
    draw_bn(d,(570,1195),"সচেতন থাকুন",font(30,True),(8,38,48),anchor="lm")
    return im


def telegram_preview(image, task, title, queue_row):
    token=os.environ.get("TELEGRAM_BOT_TOKEN","")
    chat=os.environ.get("TELEGRAM_CHAT_ID","")
    if not token or not chat:
        raise RuntimeError("Telegram secrets missing; image approval is mandatory")
    buf=io.BytesIO()
    image.save(buf,format="JPEG",quality=91,optimize=True)
    buf.seek(0)
    markup={"inline_keyboard":[
      [{"text":"✅ অনুমোদন","callback_data":f"IMG_APPROVE_{queue_row}"},
       {"text":"🔄 নতুন ছবি","callback_data":f"IMG_REGENERATE_{queue_row}"}],
      [{"text":"❌ বাতিল","callback_data":f"IMG_REJECT_{queue_row}"}]
    ]}
    r=requests.post(f"https://api.telegram.org/bot{token}/sendPhoto",
      data={"chat_id":chat,"caption":f"🖼️ <b>Home BD Info ছবি প্রিভিউ</b>\\n{title}\\nছবি: {task}",
            "parse_mode":"HTML","reply_markup":json.dumps(markup,ensure_ascii=False)},
      files={"photo":("homebdinfo-preview.jpg",buf,"image/jpeg")},timeout=60)
    r.raise_for_status()
    data=r.json()
    if not data.get("ok"): raise RuntimeError("Telegram preview failed: "+str(data))
    return str(data["result"]["message_id"])

def fb_publish(image,caption):
    buf=io.BytesIO(); image.save(buf,format="JPEG",quality=91,optimize=True); buf.seek(0)
    digest=hashlib.sha256(buf.getvalue()).hexdigest()
    res=requests.post(f"{API}/{FB_PAGE_ID}/photos",
      data={"published":"true","caption":caption,"access_token":FB_TOKEN},
      files={"source":("homebdinfo.jpg",buf,"image/jpeg")},timeout=90)
    res.raise_for_status(); data=res.json()
    photo_id=data.get("id"); post_id=data.get("post_id") or photo_id
    if not photo_id: raise RuntimeError(f"Facebook photo response missing id: {data}")
    return digest,str(photo_id),str(post_id)

def add_first_comment(post_id,url):
    if not post_id: raise RuntimeError("Facebook post_id missing; cannot attach first comment")
    r=requests.post(f"{API}/{post_id}/comments",data={
      "message":f"বিস্তারিত গাইডটি পড়ুন: {url}","access_token":FB_TOKEN},timeout=45)
    r.raise_for_status()

def main():
    ss=connect(); src=ss.worksheet("Shorts_Queue")
    q=ensure_ws(ss,QUEUE,QH); reg=ensure_ws(ss,REGISTRY,RH)
    src_rows=src.get_all_values()
    if not src_rows: return
    hm={h:i for i,h in enumerate(src_rows[0])}
    required=["Post ID","Post Title","Post URL","Facebook URL","Bangla Voiceover Script","Facebook Status","Facebook Published At"]
    missing=[h for h in required if h not in hm]
    if missing: raise RuntimeError("Shorts_Queue missing required headers: "+", ".join(missing))
    qrows=values(q); known={str(x.get("Task ID","")) for x in qrows}
    # Enqueue each successful Reel once; preferred image offsets are +2h, +5h, +8h, +11h.
    for idx,row in enumerate(src_rows[1:],start=2):
        get=lambda k: row[hm[k]] if hm[k]<len(row) else ""
        if get("Facebook Status").strip().upper()!="PUBLISHED": continue
        published=parse_dt(get("Facebook Published At"))
        if not published or published < ACTIVATION_UTC: continue
        post_id=get("Post ID").strip()
        task_base=f"row-{idx}-{post_id}"
        if any(t.startswith(task_base+"-") for t in known): continue
        title=get("Post Title").strip(); script=get("Bangla Voiceover Script").strip(); url=get("Post URL").strip(); reel_url=get("Facebook URL").strip()
        if not url.startswith("https://"): continue
        article=article_text(url)
        cards=generate_cards(title,script,article)
        now=utcnow()
        for n,card in enumerate(cards,1):
            task=f"{task_base}-{n}"
            caption=str(card.get("caption") or title).strip()+"\n\n#HomeBDInfo"
            schedule=published+timedelta(hours=IMAGE_OFFSETS_HOURS[n-1])
            image=render(card,n)
            card_json=json.dumps(card,ensure_ascii=False)
            queue_row=len(q.get_all_values())+1
            q.append_row([task,idx,post_id,title,script,url,published.isoformat(),n,schedule.isoformat(),"PENDING_APPROVAL","","","",caption,0,"",card_json,"","",reel_url],value_input_option="USER_ENTERED")
            message_id=telegram_preview(image,task,title,queue_row)
            q.update_cell(queue_row,18,message_id)
            q.update_cell(queue_row,19,utcnow().isoformat())
            known.add(task)
        print(f"Enqueued four image posts for Shorts row {idx}")
    # Recover any Telegram preview interrupted by a transient API failure.
    recover_missing_previews(q)
    # Schedule all approved images together, balancing both daily Reels.
    plan_approved_queue(q,reg)
    # Process at most one due task per run, avoiding bursts and overlapping workflow jobs.
    qrows=values(q); registered={str(x.get("Image SHA256","")) for x in values(reg)}
    for offset,item in enumerate(qrows,start=2):
        if item.get("Status")=="REGENERATE_REQUESTED":
            try:
                cards=generate_cards(item.get("Post Title",""),item.get("Voiceover Script",""),article_text(item.get("Post URL","")))
                card=cards[int(item.get("Image Number") or 1)-1]
                image=render(card,int(item.get("Image Number") or 1))
                # Send the replacement preview before marking it pending approval.
                # If Telegram fails, keep REGENERATE_REQUESTED so the next run retries.
                message_id=telegram_preview(image,item.get("Task ID",""),item.get("Post Title",""),offset)
                item["Card JSON"]=json.dumps(card,ensure_ascii=False)
                item["Status"]="PENDING_APPROVAL"
                item["Telegram Message ID"]=message_id
                item["Preview Sent At UTC"]=utcnow().isoformat()
                item["Last Error"]=""
                update_row(q,offset,item,QH)
                print("Replacement preview sent for",item.get("Task ID"))
            except Exception as e:
                item["Status"]="REGENERATE_REQUESTED"
                item["Last Error"]="Regenerate retry: "+str(e)[:900]
                update_row(q,offset,item,QH)
                print("Replacement preview failed; queued for retry:",e)
            continue
        if item.get("Status")!="APPROVED": continue
        due=parse_dt(item.get("Scheduled At UTC"))
        if not due or due>utcnow(): continue
        source_row=int(item.get("Source Row") or 0)
        if source_row<2 or source_row>len(src_rows): continue
        get=lambda k: src_rows[source_row-1][hm[k]] if hm[k]<len(src_rows[source_row-1]) else ""
        # Rebuild same card data only if needed; content generation remains deterministic enough.
        card=json.loads(item.get("Card JSON") or "{}")
        if not card: raise RuntimeError("Approved card JSON missing; refusing to publish")
        image=render(card,int(item.get("Image Number") or 1))
        buf=io.BytesIO(); image.save(buf,format="JPEG",quality=91,optimize=True)
        digest=hashlib.sha256(buf.getvalue()).hexdigest()
        if digest in registered:
            item["Status"]="DUPLICATE_SKIPPED"; item["Image SHA256"]=digest
            update_row(q,offset,item,QH); continue
        # Mark in progress before remote API calls. No automatic retry after ambiguous remote timeout.
        item["Status"]="PUBLISHING"; item["Image SHA256"]=digest
        item["Attempt Count"]=str(int(item.get("Attempt Count") or 0)+1)
        update_row(q,offset,item,QH)
        try:
            digest,photo_id,post_id=fb_publish(image,item.get("Caption",""))
            item["Facebook Photo ID"]=photo_id; item["Facebook Post ID"]=post_id
            image_number=int(item.get("Image Number") or 0)
            if image_number==1:
                add_first_comment(post_id,item.get("Post URL",""))
            elif image_number==2:
                reel_link=item.get("Facebook Reel URL","").strip()
                if reel_link.startswith("https://"):
                    add_first_comment(post_id,reel_link)
                else:
                    print("Facebook Reel URL missing; published image without a link comment.")
            item["Status"]="PUBLISHED"; item["Last Error"]=""
            reg.append_row([digest,item.get("Task ID"),item.get("Source Row"),item.get("Image Number"),post_id,utcnow().isoformat(),"UNIQUE"],value_input_option="USER_ENTERED")
        except Exception as e:
            item["Status"]="VERIFY_REQUIRED"; item["Last Error"]=str(e)[:1000]
            print("Publish needs manual verification; will not blindly retry:",e)
        update_row(q,offset,item,QH)
        break

if __name__=="__main__":
    main()
