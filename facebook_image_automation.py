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
QH=["Task ID","Source Row","Post ID","Post Title","Voiceover Script","Post URL","Reel Published At","Image Number","Scheduled At UTC","Status","Image SHA256","Facebook Photo ID","Facebook Post ID","Caption","Attempt Count","Last Error","Card JSON","Telegram Message ID","Preview Sent At UTC","Facebook Reel URL","Image Release ID","Image Release Tag","Image Release Status"]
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
    """Reflow overdue approvals while preserving future slots and global spacing."""
    rows=values(q)
    completed=[parse_dt(x.get("Published At UTC")) for x in values(reg)]
    completed.extend(parse_dt(x.get("Published At UTC")) for x in rows
                     if x.get("Status")=="PUBLISHED")
    completed=[x for x in completed if x]
    now=utcnow()
    cursor=max(completed)+MIN_IMAGE_GAP if completed else now
    cursor=max(cursor,now)
    approved=[]
    for row_no,item in enumerate(rows,start=2):
        # An image is eligible only after an explicit Telegram approval.
        if item.get("Status")!="APPROVED": continue
        reel_at=parse_dt(item.get("Reel Published At"))
        image_no=int(item.get("Image Number") or 1)
        if not reel_at: continue
        offset=IMAGE_OFFSETS_HOURS[min(max(image_no-1,0),3)]
        reel_preferred=(reel_at.astimezone(BD_TZ)+timedelta(hours=offset)).astimezone(timezone.utc)
        existing= parse_dt(item.get("Scheduled At UTC"))
        # Keep an already-future slot stable; only expired slots are reflowed.
        preferred=existing if existing and existing>now else reel_preferred
        approved.append((preferred,reel_at,image_no,row_no,item))
    approved.sort(key=lambda x:(x[0],x[1],x[2]))
    for preferred,reel_at,image_no,row_no,item in approved:
        scheduled=max(preferred,cursor)
        scheduled=avoid_reel_windows(scheduled)
        item["Scheduled At UTC"]=scheduled.astimezone(timezone.utc).isoformat()
        update_row(q,row_no,item,QH)
        cursor=scheduled+MIN_IMAGE_GAP
    print(f"Global queue replanned: {len(approved)} explicitly approved images; "
          f"overdue items start no earlier than {now.isoformat()}, "
          f"minimum gap {MIN_IMAGE_GAP}.")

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
    paths=(["/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf","/usr/share/fonts/truetype/noto/NotoSansBengali-SemiBold.ttf"] if bold else ["/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf"])
    for p in paths:
        if os.path.exists(p): return ImageFont.truetype(p,size)
    return ImageFont.load_default()

def latin_font(size,bold=False):
    paths=(["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf","/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"] if bold else ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf","/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"])
    for p in paths:
        if os.path.exists(p): return ImageFont.truetype(p,size)
    return ImageFont.load_default()

def _mixed_runs(text,bengali_font,english_font):
    """Split mixed Bengali/Latin text so each script uses a font that has its glyphs."""
    parts=re.findall(r"[\\u0980-\\u09ff\\u200c\\u200d]+|[A-Za-z0-9][A-Za-z0-9._+/#%:-]*|\\s+|.",str(text or ""),re.UNICODE)
    out=[]
    for part in parts:
        if not part: continue
        use_latin=bool(re.search(r"[A-Za-z0-9]",part)) and not re.search(r"[\\u0980-\\u09ff]",part)
        f=english_font if use_latin else bengali_font
        out.append((part,f))
    return out

def _mixed_width(draw,text,bengali_font,english_font):
    total=0
    for part,f in _mixed_runs(text,bengali_font,english_font):
        try: total+=draw.textlength(part,font=f,direction="ltr",language="bn" if f==bengali_font else "en")
        except Exception: total+=draw.textlength(part,font=f)
    return total

def draw_bn(draw,xy,txt,f,fill,anchor=None):
    """Draw Bengali and embedded English/numbers with script-appropriate fonts."""
    ef=latin_font(f.size, "bold" in str(getattr(f,"path","")).lower() or "semibold" in str(getattr(f,"path","")).lower())
    runs=_mixed_runs(txt,f,ef)
    total=_mixed_width(draw,txt,f,ef)
    x,y=xy
    vertical="m" if anchor and anchor.endswith("m") else ("d" if anchor and anchor.endswith("d") else "a")
    if anchor and anchor.startswith("m"): x-=total/2
    elif anchor and anchor.startswith("r"): x-=total
    run_anchor="l"+vertical if vertical!="a" else None
    for part,rf in runs:
        try: draw.text((int(round(x)),y),part,font=rf,fill=fill,anchor=run_anchor,direction="ltr",language="bn" if rf==f else "en")
        except Exception:
            draw.text((int(round(x)),y),part,font=rf,fill=fill,anchor=run_anchor)
        try: x+=draw.textlength(part,font=rf,direction="ltr",language="bn" if rf==f else "en")
        except Exception: x+=draw.textlength(part,font=rf)

def _wrap_bn(draw,text,f,max_width):
    ef=latin_font(f.size, getattr(f,"weight",0)>=600)
    words=str(text or "").split()
    lines=[]; current=""
    for word in words:
        trial=(current+" "+word).strip()
        width=_mixed_width(draw,trial,f,ef)
        if width>max_width and current:
            lines.append(current); current=word
        else:
            current=trial
    if current: lines.append(current)
    return lines

def render(card,number,logo_path="logo.png"):
    """Four coordinated editorial layouts for Home BD Info infographic cards."""
    W,H=1080,1350
    variant=(int(number)-1)%4
    # One brand identity, four restrained treatments: green, ivory and muted red.
    palettes=[
        ((8,48,39),(15,82,62),(207,73,58)),
        ((13,62,49),(8,43,39),(190,65,53)),
        ((244,241,229),(225,232,218),(187,65,53)),
        ((8,45,42),(22,91,68),(218,83,62))
    ]
    top,bottom,accent=palettes[variant]
    im=Image.new("RGB",(W,H),top); px=im.load()
    for y in range(H):
        t=y/(H-1)
        col=tuple(int(top[i]*(1-t)+bottom[i]*t) for i in range(3))
        for x in range(W): px[x,y]=col
    d=ImageDraw.Draw(im)
    dark=(13,55,43); cream=(250,249,243); ivory=(248,246,237)
    red=(199,67,54); gold=(220,170,83)

    # Background treatment changes subtly for each image, while staying on-brand.
    if variant==0:
        d.rounded_rectangle((38,38,1042,1312),radius=42,outline=gold,width=3)
        d.arc((860,-140,1170,170),180,300,fill=(49,126,94),width=5)
        d.arc((-180,1110,130,1420),260,70,fill=(49,126,94),width=5)
    elif variant==1:
        d.rectangle((0,0,24,H),fill=red)
        d.rectangle((24,0,34,H),fill=gold)
        d.ellipse((850,1030,1190,1370),fill=(12,71,55))
        d.ellipse((910,1090,1130,1310),outline=(56,133,99),width=5)
    elif variant==2:
        d.rectangle((0,0,W,18),fill=red)
        d.rounded_rectangle((38,38,1042,1312),radius=36,outline=dark,width=3)
        d.ellipse((850,-140,1170,180),outline=(192,207,187),width=6)
    else:
        d.rounded_rectangle((38,38,1042,1312),radius=42,outline=gold,width=3)
        d.polygon([(0,0),(1080,0),(1080,25),(0,170)],fill=(10,66,51))
        d.arc((-170,1050,170,1390),270,90,fill=red,width=7)

    # Consistent compact brand header; Bengali and English use their proper fonts.
    header_fill=ivory if variant!=2 else dark
    brand_text=dark if variant!=2 else ivory
    d.rounded_rectangle((76,72,1004,174),radius=26,fill=header_fill)
    d.ellipse((99,86,174,161),fill=dark)
    d.line((116,124,136,105,157,124),fill=(255,255,255),width=6)
    d.line((122,122,122,148,151,148,151,122),fill=(255,255,255),width=5)
    d.rectangle((134,132,141,148),fill=red)
    draw_bn(d,(202,123),"হোম বিডি ইনফো",font(34,True),brand_text,anchor="lm")
    d.text((204,151),"HOME BD INFO",font=latin_font(15,True),fill=brand_text,anchor="lm")

    heading=str(card.get("heading","গুরুত্বপূর্ণ তথ্য")).strip()
    body=str(card.get("body","")).strip()
    title_light=variant in (0,1,3)
    title_color=(255,235,190) if title_light else dark
    label_color=gold if title_light else red
    draw_bn(d,(100,225),"জেনে নিন",font(26,True),label_color)
    hf=font(57,True)
    hlines=_wrap_bn(d,heading,hf,880)
    if len(hlines)>2:
        hf=font(49,True); hlines=_wrap_bn(d,heading,hf,880)
    hy=280
    for line in hlines[:3]:
        draw_bn(d,(100,hy),line,hf,title_color)
        hy+=72
    d.rounded_rectangle((100,hy+4,235,hy+12),radius=4,fill=accent)

    # Correct Bengali sentence splitting; preserve all source text.
    sentences=[s.strip() for s in re.split(r"(?<=[।!?])\s+",body) if s.strip()]
    if not sentences: sentences=[body or "বিস্তারিত তথ্য শিগগিরই জানানো হবে।"]
    if len(sentences)>3:
        sentences=[" ".join(sentences[:2])]+sentences[2:3]

    content_top=hy+55
    footer_top=1185
    available=footer_top-content_top-20
    chosen_size=42 if len(sentences)<=2 else 38
    bf=font(chosen_size,False)
    line_h=59 if chosen_size==42 else 53
    wrapped=[_wrap_bn(d,s,bf,760) for s in sentences]
    card_heights=[max(112,len(lines)*line_h+48) for lines in wrapped]
    gap=20
    needed=sum(card_heights)+gap*(len(card_heights)-1)
    if needed>available:
        chosen_size=35; bf=font(chosen_size,False); line_h=49
        wrapped=[_wrap_bn(d,s,bf,760) for s in sentences]
        card_heights=[max(104,len(lines)*line_h+42) for lines in wrapped]
        gap=14; needed=sum(card_heights)+gap*(len(card_heights)-1)
    if needed>available:
        line_h=43; gap=8
        card_heights=[max(92,len(lines)*line_h+32) for lines in wrapped]
        needed=sum(card_heights)+gap*(len(card_heights)-1)
    cy=content_top+max(0,(available-needed)//2)

    # Four different information treatments; same readable type scale and spacing.
    if variant==0:
        # Editorial stack: separate ivory fact cards.
        for lines,ch in zip(wrapped,card_heights):
            d.rounded_rectangle((76,cy,1004,cy+ch),radius=25,fill=cream)
            d.rounded_rectangle((76,cy+18,88,cy+ch-18),radius=5,fill=red)
            ty=cy+(ch-len(lines)*line_h)//2
            for line in lines:
                draw_bn(d,(130,ty),line,bf,dark); ty+=line_h
            cy+=ch+gap
    elif variant==1:
        # Single editorial panel with dividers, like a compact magazine explainer.
        panel_h=needed+34
        d.rounded_rectangle((76,cy-17,1004,cy-17+panel_h),radius=30,fill=cream)
        d.rounded_rectangle((76,cy-17,1004,cy+8),radius=12,fill=red)
        for i,(lines,ch) in enumerate(zip(wrapped,card_heights)):
            ty=cy+(ch-len(lines)*line_h)//2
            for line in lines:
                draw_bn(d,(132,ty),line,bf,dark); ty+=line_h
            cy+=ch+gap
            if i<len(wrapped)-1:
                d.line((132,cy-gap//2,948,cy-gap//2),fill=(218,220,207),width=2)
    elif variant==2:
        # Light paper layout on a pale background, with alternating red/green markers.
        for i,(lines,ch) in enumerate(zip(wrapped,card_heights)):
            d.rounded_rectangle((76,cy,1004,cy+ch),radius=18,fill=cream,outline=(213,218,205),width=2)
            marker=red if i%2==0 else (28,112,78)
            d.ellipse((108,cy+ch//2-12,132,cy+ch//2+12),fill=marker)
            ty=cy+(ch-len(lines)*line_h)//2
            for line in lines:
                draw_bn(d,(160,ty),line,bf,dark); ty+=line_h
            cy+=ch+gap
    else:
        # Dark feature panel with warm inset cards and a strong left accent.
        panel_h=needed+36
        d.rounded_rectangle((76,cy-18,1004,cy-18+panel_h),radius=30,fill=(7,55,43),outline=(64,133,99),width=2)
        for i,(lines,ch) in enumerate(zip(wrapped,card_heights)):
            d.rounded_rectangle((104,cy,976,cy+ch),radius=20,fill=ivory)
            d.rounded_rectangle((104,cy+16,115,cy+ch-16),radius=5,fill=red if i%2==0 else gold)
            ty=cy+(ch-len(lines)*line_h)//2
            for line in lines:
                draw_bn(d,(150,ty),line,bf,dark); ty+=line_h
            cy+=ch+gap

    # Fixed brand tagline on every image.
    footer_fill=dark if variant==2 else ivory
    footer_text=ivory if variant==2 else dark
    d.rounded_rectangle((150,1210,930,1280),radius=22,fill=footer_fill)
    draw_bn(d,(540,1245),"সঠিক তথ্য, সহজ জীবন",font(31,True),footer_text,anchor="mm")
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
      [{"text":"✅ অনুমোদন — নির্ধারিত সময়ে","callback_data":f"IMG_APPROVE_{queue_row}"}],
      [{"text":"⚡ এখনই প্রকাশ","callback_data":f"IMG_PUBLISHNOW_{queue_row}"}],
      [{"text":"🔄 নতুন ছবি","callback_data":f"IMG_REGENERATE_{queue_row}"},
       {"text":"❌ বাতিল","callback_data":f"IMG_REJECT_{queue_row}"}]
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

def github_headers():
    token=os.environ.get("GITHUB_TOKEN","").strip()
    if not token: raise RuntimeError("GITHUB_TOKEN missing; cannot store image files in GitHub Releases")
    return {"Authorization":f"Bearer {token}","Accept":"application/vnd.github+json",
            "X-GitHub-Api-Version":"2022-11-28"}

def create_or_resume_image_release(task_base,title,images):
    """Store all four JPGs in one Release for this Reel; resume missing assets safely."""
    repo=os.environ.get("GITHUB_REPOSITORY","").strip()
    if not repo or "/" not in repo: raise RuntimeError("GITHUB_REPOSITORY missing or invalid")
    tag="image-reel-"+re.sub(r"[^A-Za-z0-9._-]+","-",task_base).strip("-")
    base=f"https://api.github.com/repos/{repo}"
    headers=github_headers()
    lookup=requests.get(f"{base}/releases/tags/{tag}",headers=headers,timeout=45)
    if lookup.status_code==404:
        created=requests.post(f"{base}/releases",headers=headers,json={
            "tag_name":tag,"name":f"Home BD Info Images - {title[:80]}",
            "body":"Four Facebook image posts generated for one published Reel.",
            "draft":False,"prerelease":False},timeout=60)
        created.raise_for_status()
        release=created.json()
    else:
        lookup.raise_for_status()
        release=lookup.json()
    release_id=str(release["id"])
    upload_url=release["upload_url"].split("{",1)[0]
    existing={a.get("name") for a in release.get("assets",[])}
    for number,image in enumerate(images,1):
        name=f"image_{number}.jpg"
        if name in existing: continue
        buf=io.BytesIO()
        image.save(buf,format="JPEG",quality=91,optimize=True)
        upload=requests.post(upload_url,params={"name":name},
            headers={**headers,"Content-Type":"image/jpeg"},
            data=buf.getvalue(),timeout=120)
        upload.raise_for_status()
        print(f"Uploaded {name} to GitHub Release {release_id}")
    return release_id,tag

def store_image_revision(release_id,image_number,image):
    """Add a regenerated preview as a new Release asset; never remove the prior asset."""
    repo=os.environ.get("GITHUB_REPOSITORY","").strip()
    headers=github_headers()
    base=f"https://api.github.com/repos/{repo}"
    response=requests.get(f"{base}/releases/{release_id}",headers=headers,timeout=45)
    response.raise_for_status()
    release=response.json()
    buf=io.BytesIO()
    image.save(buf,format="JPEG",quality=91,optimize=True)
    payload=buf.getvalue()
    digest=hashlib.sha256(payload).hexdigest()[:12]
    name=f"image_{int(image_number)}_revision_{digest}.jpg"
    if any(a.get("name")==name for a in release.get("assets",[])):
        return name
    upload=requests.post(release["upload_url"].split("{",1)[0],params={"name":name},
        headers={**headers,"Content-Type":"image/jpeg"},data=payload,timeout=120)
    upload.raise_for_status()
    print(f"Stored regenerated image as {name} in Release {release_id}")
    return name

def cleanup_completed_image_releases(q):
    """Delete a Reel's image Release only after all four Facebook posts are confirmed PUBLISHED."""
    rows=values(q)
    groups={}
    for row_no,item in enumerate(rows,start=2):
        rid=str(item.get("Image Release ID","")).strip()
        if not rid or item.get("Image Release Status")=="DELETED": continue
        key=(rid,str(item.get("Source Row","")),str(item.get("Post ID","")))
        groups.setdefault(key,[]).append((row_no,item))
    headers=github_headers()
    repo=os.environ.get("GITHUB_REPOSITORY","").strip()
    for (release_id,source_row,post_id),entries in groups.items():
        if len(entries)!=4: continue
        if {str(x.get("Image Number","")) for _,x in entries}!={"1","2","3","4"}: continue
        if not all(x.get("Status")=="PUBLISHED" for _,x in entries): continue
        response=requests.delete(f"https://api.github.com/repos/{repo}/releases/{release_id}",
                                 headers=headers,timeout=45)
        if response.status_code not in (204,404):
            response.raise_for_status()
        for row_no,item in entries:
            item["Image Release Status"]="DELETED"
            item["Last Error"]=""
            update_row(q,row_no,item,QH)
        print(f"Deleted image Release {release_id}; all four Facebook posts are PUBLISHED.")

def ensure_releases_for_existing_queue(q):
    """Backfill GitHub Releases for four-image Reel groups already present in Image_Queue."""
    groups={}
    for row_no,item in enumerate(values(q),start=2):
        key=(str(item.get("Source Row","")),str(item.get("Post ID","")))
        groups.setdefault(key,[]).append((row_no,item))
    for (source_row,post_id),entries in groups.items():
        if len(entries)!=4: continue
        if {str(x.get("Image Number","")) for _,x in entries}!={"1","2","3","4"}: continue
        if all(x.get("Image Release ID") and x.get("Image Release Status")=="STORED" for _,x in entries): continue
        if all(x.get("Status")=="PUBLISHED" for _,x in entries): continue
        try:
            ordered=sorted(entries,key=lambda pair:int(pair[1].get("Image Number") or 0))
            cards=[json.loads(item.get("Card JSON") or "{}") for _,item in ordered]
            if not all(cards): raise RuntimeError("Card JSON missing in an existing queue group")
            images=[render(card,int(item.get("Image Number") or 1)) for (_,item),card in zip(ordered,cards)]
            existing_id=next((str(x.get("Image Release ID")) for _,x in entries if x.get("Image Release ID")), "")
            existing_tag=next((str(x.get("Image Release Tag")) for _,x in entries if x.get("Image Release Tag")), "")
            if existing_id:
                release_id,release_tag=existing_id,existing_tag
            else:
                title=ordered[0][1].get("Post Title","")
                release_id,release_tag=create_or_resume_image_release(
                    f"row-{source_row}-{post_id}",title,images)
            for row_no,item in entries:
                item["Image Release ID"]=release_id
                item["Image Release Tag"]=release_tag
                item["Image Release Status"]="STORED"
                update_row(q,row_no,item,QH)
            print(f"Backfilled image Release {release_id} for existing Reel queue group.")
        except Exception as e:
            for row_no,item in entries:
                item["Last Error"]="GitHub Release storage retry: "+str(e)[:800]
                update_row(q,row_no,item,QH)
            print("Existing image Release backfill failed; keeping queue images:",e)

def main():
    ss=connect(); src=ss.worksheet("Shorts_Queue")
    q=ensure_ws(ss,QUEUE,QH); reg=ensure_ws(ss,REGISTRY,RH)
    src_rows=src.get_all_values()
    if not src_rows: return
    hm={h:i for i,h in enumerate(src_rows[0])}
    required=["Post ID","Post Title","Post URL","Facebook URL","Bangla Voiceover Script","Facebook Status","Facebook Published At"]
    missing=[h for h in required if h not in hm]
    if missing: raise RuntimeError("Shorts_Queue missing required headers: "+", ".join(missing))
    # Schedule all approved images together, balancing both daily Reels.
    plan_approved_queue(q,reg)
    # Process at most one due task per run, avoiding bursts and overlapping workflow jobs.
    qrows=values(q); registered={str(x.get("Image SHA256","")) for x in values(reg)}
    processed_task=False
    # Immediate requests always go first; scheduled approvals are processed by due time.
    ordered=sorted(enumerate(qrows,start=2), key=lambda pair: (
        0 if pair[1].get("Status")=="PUBLISH_NOW" else
        1 if pair[1].get("Status")=="APPROVED" else 2,
        parse_dt(pair[1].get("Scheduled At UTC")) or datetime.max.replace(tzinfo=timezone.utc)
    ))
    for offset,item in ordered:
        if item.get("Status")=="REGENERATE_REQUESTED":
            try:
                cards=generate_cards(item.get("Post Title",""),item.get("Voiceover Script",""),article_text(item.get("Post URL","")))
                card=cards[int(item.get("Image Number") or 1)-1]
                image=render(card,int(item.get("Image Number") or 1))
                if not item.get("Image Release ID") or item.get("Image Release Status")!="STORED":
                    raise RuntimeError("Cannot regenerate: image Release is not safely stored")
                store_image_revision(item["Image Release ID"],int(item.get("Image Number") or 1),image)
                # Add a new versioned Release asset; the previous asset is retained.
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
        status=item.get("Status")
        if status not in ("APPROVED","PUBLISH_NOW"): continue
        if not item.get("Image Release ID") or item.get("Image Release Status")!="STORED":
            item["Last Error"]="GitHub Release storage is not confirmed; Facebook publication is paused."
            update_row(q,offset,item,QH)
            continue
        # PUBLISH_NOW bypasses the schedule immediately; APPROVED waits until due.
        if status=="APPROVED":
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
        processed_task=True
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
    if processed_task:
        cleanup_completed_image_releases(q)
        print("Priority image task processed; skipping slow Reel image generation this run.")
        return
    qrows=values(q); known={str(x.get("Task ID","")) for x in qrows}
    # Enqueue each successful Reel once; preferred image offsets are +2h, +5h, +8h, +11h.
    for idx,row in enumerate(src_rows[1:],start=2):
        get=lambda k: row[hm[k]] if hm[k]<len(row) else ""
        if get("Facebook Status").strip().upper()!="PUBLISHED": continue
        published=parse_dt(get("Facebook Published At"))
        if not published or published < ACTIVATION_UTC: continue
        post_id=get("Post ID").strip()
        task_base=f"row-{idx}-{post_id}"
        if all(f"{task_base}-{n}" in known for n in range(1,5)): continue
        title=get("Post Title").strip(); script=get("Bangla Voiceover Script").strip(); url=get("Post URL").strip(); reel_url=get("Facebook URL").strip()
        if not url.startswith("https://"): continue
        article=article_text(url)
        cards=generate_cards(title,script,article)
        now=utcnow()
        rendered=[render(card,n) for n,card in enumerate(cards,1)]
        # One Release contains all four images. No Release is deleted until all four
        # corresponding Facebook photo posts have reached PUBLISHED.
        release_id,release_tag=create_or_resume_image_release(task_base,title,rendered)
        for n,(card,image) in enumerate(zip(cards,rendered),1):
            task=f"{task_base}-{n}"
            if task in known: continue
            caption=str(card.get("caption") or title).strip()+"\n\n#HomeBDInfo"
            schedule=published+timedelta(hours=IMAGE_OFFSETS_HOURS[n-1])
            card_json=json.dumps(card,ensure_ascii=False)
            queue_row=len(q.get_all_values())+1
            q.append_row([task,idx,post_id,title,script,url,published.isoformat(),n,schedule.isoformat(),"PENDING_APPROVAL","","","",caption,0,"",card_json,"","",reel_url,release_id,release_tag,"STORED"],value_input_option="USER_ENTERED")
            known.add(task)
        print(f"Enqueued four image posts for Shorts row {idx}; Release {release_id} stores all JPGs.")
        # Bound each run to one Reel: a backlog must not monopolize the 30-minute worker.
        # The next five-minute run resumes from the next Reel because these four task IDs now exist.
        break
    # Ensure pre-existing four-image queue groups are also stored in Releases.
    ensure_releases_for_existing_queue(q)
    # Recover any Telegram preview interrupted by a transient API failure.
    recover_missing_previews(q)
    # Cleanup is checked on every run. A Release remains untouched unless all four
    # image rows for that Reel are successfully marked PUBLISHED.
    cleanup_completed_image_releases(q)

if __name__=="__main__":
    main()
