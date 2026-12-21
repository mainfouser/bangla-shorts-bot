#!/usr/bin/env python3
"""Independent trend-led HomeBDInfo Facebook image publisher; Shorts_Queue is never accessed."""
import os,re,io,json,hashlib,xml.etree.ElementTree as ET,time
from datetime import datetime,timedelta,timezone
import requests,gspread
from bs4 import BeautifulSoup
from PIL import Image,ImageDraw,ImageOps
from google.oauth2.service_account import Credentials
import facebook_image_automation as legacy

SHEET_ID=os.environ["SHEET_ID"]; CREDS=json.loads(os.environ["GOOGLE_CREDENTIALS"])
FB_PAGE_ID=os.environ["FB_PAGE_ID"]; FB_TOKEN=os.environ["FB_PAGE_ACCESS_TOKEN"]
TG=os.environ.get("TELEGRAM_BOT_TOKEN",""); CHAT=os.environ.get("TELEGRAM_CHAT_ID","")
GEMINI=os.environ.get("GEMINI_API_KEY",""); MODEL=os.environ.get("IMAGE_TEXT_MODEL","gemini-3.1-flash-lite")
BLOG="https://www.homebdinfo.com"; BD=timezone(timedelta(hours=6))
Q="Trend_Image_Queue"; R="Trend_Image_Registry"; S="Trend_Image_State"
QH=["Task ID","Post ID","Post Title","Post URL","Post Updated","Image Number","Image Type","Scheduled At UTC","Status","Angle","Angle Fingerprint","Content Fingerprint","Image URL","Card JSON","Caption","Image SHA256","Facebook Photo ID","Facebook Post ID","Telegram Message ID","Attempt Count","Last Error","Created At UTC","Published At UTC","Trend Terms"]
RH=["Task ID","Post ID","Post URL","Image Type","Angle","Angle Fingerprint","Content Fingerprint","Image SHA256","Facebook Post ID","Published At UTC","Trend Terms","Image URL"]
SH=["Key","Value"]
def now(): return datetime.now(timezone.utc)
def iso(x): return x.astimezone(timezone.utc).isoformat()
def dt(x):
 try:
  d=datetime.fromisoformat(str(x).replace("Z","+00:00")); return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)
 except: return None
def connect(): return gspread.authorize(Credentials.from_service_account_info(CREDS,scopes=["https://www.googleapis.com/auth/spreadsheets","https://www.googleapis.com/auth/drive"])).open_by_key(SHEET_ID)
def sheet(ss,name,headers):
 try: w=ss.worksheet(name)
 except gspread.WorksheetNotFound: w=ss.add_worksheet(title=name,rows=2000,cols=len(headers))
 h=w.row_values(1)
 if not h: w.append_row(headers)
 elif h[:len(headers)]!=headers:
  if h==headers[:len(h)]: w.update(range_name=f"A1:{gspread.utils.rowcol_to_a1(1,len(headers))}",values=[headers])
  else: raise RuntimeError(f"{name} header mismatch; existing data preserved")
 return w
def rows(w):
 a=w.get_all_values(); return [dict(zip(a[0],x+[""]*(len(a[0])-len(x)))) for x in a[1:]] if a else []
def upd(w,n,x):
 w.update(range_name=f"A{n}:{gspread.utils.rowcol_to_a1(n,len(QH))}",values=[[x.get(h,"") for h in QH]],value_input_option="USER_ENTERED")
def sha(x): return hashlib.sha256(str(x).encode()).hexdigest()
def trends():
 r=requests.get("https://trends.google.com/trending/rss?geo=BD",headers={"User-Agent":"Mozilla/5.0"},timeout=35); r.raise_for_status()
 root=ET.fromstring(r.content); return [(i.findtext("title") or "").strip() for i in root.findall(".//item") if (i.findtext("title") or "").strip()][:30]
def sitemap_urls():
 """Read every Blogger post URL from the site's sitemap index and child sitemaps."""
 session=requests.Session()
 session.headers.update({"User-Agent":"Mozilla/5.0 (compatible; HomeBDInfoTrendBot/1.0; +https://www.homebdinfo.com/)","Accept":"application/xml,text/xml,text/html,*/*"})
 root_url=BLOG.rstrip("/")+"/sitemap.xml"
 seen=set(); page_urls=set(); pending=[root_url]
 while pending:
  sm=pending.pop(0)
  if sm in seen: continue
  seen.add(sm)
  r=session.get(sm,timeout=45); r.raise_for_status()
  try: root=ET.fromstring(r.content)
  except ET.ParseError as e: raise RuntimeError(f"Invalid sitemap XML at {sm}: {e}")
  tag=root.tag.rsplit("}",1)[-1].lower()
  locs=[(x.text or "").strip() for x in root.iter() if x.tag.rsplit("}",1)[-1].lower()=="loc" and (x.text or "").strip()]
  if tag=="sitemapindex":
   for u in locs:
    if u.startswith(BLOG) and u not in seen: pending.append(u)
  elif tag=="urlset":
   for u in locs:
    if not u.startswith(BLOG): continue
    path=requests.utils.urlparse(u).path.lower()
    if path.endswith(".html") and "/20" in path and "/p/" not in path and "/search" not in path:
     page_urls.add(u)
  else:
   raise RuntimeError(f"Unsupported sitemap document at {sm}")
 return sorted(page_urls)

def parse_post_page(url,session):
 r=session.get(url,timeout=45); r.raise_for_status()
 soup=BeautifulSoup(r.text,"html.parser")
 canonical=soup.find("link",rel="canonical")
 canonical_url=(canonical.get("href","").strip() if canonical else "") or url
 title=""
 for selector in ("h1.post-title","h1.entry-title","meta[property='og:title']","title"):
  node=soup.select_one(selector)
  if node:
   title=node.get("content","").strip() if node.name=="meta" else node.get_text(" ",strip=True)
   if title: break
 if not title: return None
 body=None
 for selector in (".post-body",".entry-content",".post-content","article"):
  node=soup.select_one(selector)
  if node and len(node.get_text(" ",strip=True))>80:
   body=node; break
 if body is None:
  node=soup.find("main") or soup.body or soup
  body=node
 content=str(body)
 text_content=body.get_text(" ",strip=True)
 if len(text_content)<80: return None
 updated=""
 for key in ("article:modified_time","article:published_time","dateModified","datePublished"):
  node=soup.find("meta",property=key) or soup.find("meta",attrs={"name":key})
  if node and node.get("content"): updated=node["content"]; break
 if not updated:
  node=soup.find("time",attrs={"datetime":True})
  if node: updated=node.get("datetime","")
 labels=[]
 for a in soup.select("a[rel~='tag'], .post-labels a, .post-label a"):
  label=a.get_text(" ",strip=True)
  if label and label not in labels: labels.append(label)
 for node in soup.select("meta[property='article:section']"):
  label=node.get("content","").strip()
  if label and label not in labels: labels.append(label)
 return {"id":canonical_url,"url":canonical_url,"title":title,"content":content,"updated":updated,"labels":labels}

def posts():
 urls=sitemap_urls()
 if not urls: raise RuntimeError("No Blogger post URLs found in sitemap.xml")
 session=requests.Session()
 session.headers.update({"User-Agent":"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36","Accept":"text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8","Accept-Language":"bn-BD,bn;q=0.9,en-US;q=0.8"})
 out=[]; failures=[]
 from concurrent.futures import ThreadPoolExecutor,as_completed
 with ThreadPoolExecutor(max_workers=6) as pool:
  futures={pool.submit(parse_post_page,u,session):u for u in urls}
  for future in as_completed(futures):
   u=futures[future]
   try:
    p=future.result()
    if p: out.append(p)
   except Exception as e:
    failures.append((u,str(e)[:180]))
 out.sort(key=lambda p:p.get("updated",""),reverse=True)
 print(f"Sitemap URLs: {len(urls)}; readable posts: {len(out)}; failed pages: {len(failures)}")
 if not out:
  detail="; ".join(f"{u}: {e}" for u,e in failures[:3])
  raise RuntimeError("Sitemap was found but no post pages could be read. "+detail)
 if failures: print("Unreadable sitemap pages (first 5): "+json.dumps(failures[:5],ensure_ascii=False))
 return out
def tok(s): return set(re.findall(r"[a-z0-9\u0980-\u09ff]+",str(s).lower()))-{"the","and","for","with","এবং","করা","হবে","কি","কী","জানুন"}
def gem(prompt):
 if not GEMINI: raise RuntimeError("GEMINI_API_KEY missing")
 url=f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
 payload={"contents":[{"parts":[{"text":prompt}]}],"generationConfig":{"responseMimeType":"application/json","temperature":0.25}}
 retry_status={408,429,500,502,503,504}; last_error=None
 for attempt in range(5):
  try:
   r=requests.post(url,params={"key":GEMINI},json=payload,timeout=100)
   if r.status_code in retry_status:
    last_error=f"Gemini temporary HTTP {r.status_code}: {r.text[:500]}"
    if attempt<4:
     wait=min(45,2**(attempt+1))
     try: wait=max(wait,int(r.headers.get("Retry-After","0")))
     except (TypeError,ValueError): pass
     print(f"Gemini temporarily unavailable (HTTP {r.status_code}); retry {attempt+1}/4 in {wait}s.")
     time.sleep(wait); continue
    raise RuntimeError(last_error)
   r.raise_for_status()
   raw=r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
   raw=re.sub(r"^\x60{3}(?:json)?|\x60{3}$","",raw).strip()
   return json.loads(raw)
  except (requests.Timeout,requests.ConnectionError) as e:
   last_error=f"Gemini network error: {e}"
   if attempt<4:
    wait=min(45,2**(attempt+1)); print(f"{last_error}; retry {attempt+1}/4 in {wait}s."); time.sleep(wait); continue
   raise RuntimeError(last_error) from e
 raise RuntimeError(last_error or "Gemini request failed")
def choose_manual(allposts,topic,registry,queue=None):
 topic=str(topic or "").strip()
 if not topic:
  terms=trends()
  selected=choose(allposts,terms,registry)
  if selected: return selected
  # Manual requests must still work when Google Trends has no relevant match.
  # Fall back to the newest post that is outside the 60-day published cooldown
  # and does not already have an active image awaiting review/publication.
  last_by_post={}
  for item in registry:
   d=dt(item.get("Published At UTC"))
   pid=item.get("Post ID")
   if d and pid and (pid not in last_by_post or d>last_by_post[pid]): last_by_post[pid]=d
  active_status={"PENDING_APPROVAL","APPROVED","PUBLISH_NOW","PUBLISHING","VERIFY_REQUIRED","REGENERATE_REQUESTED"}
  active_posts={x.get("Post ID") for x in (queue or []) if x.get("Status") in active_status}
  eligible=[]
  for post in allposts:
   last=last_by_post.get(post["id"])
   if last and now()-last<timedelta(days=60): continue
   if post["id"] in active_posts: continue
   eligible.append(post)
  eligible.sort(key=lambda p:p.get("updated",""),reverse=True)
  if eligible:
   print("No trend-linked post matched; manual request is using newest eligible post.")
   return eligible[0],["Manual image request"]
  return None
 for post in allposts:
  if topic.rstrip("/") == post["url"].rstrip("/"): return post,["Manual request"]
 q=tok(topic); ranked=[]
 for post in allposts:
  title=tok(post["title"])
  body=BeautifulSoup(post["content"],"html.parser").get_text(" ",strip=True)
  score=len(q & title)*4 + len(q & tok(body[:2500]))
  if topic.lower() in post["title"].lower(): score+=20
  if score: ranked.append((score,post))
 ranked.sort(key=lambda z:z[0],reverse=True)
 candidates=ranked[:20]
 if not candidates: return None
 brief=[{"title":x["title"],"url":x["url"],"labels":x["labels"]} for _,x in candidates]
 ans=gem("ব্যবহারকারীর ম্যানুয়াল অনুরোধের সঙ্গে সবচেয়ে প্রাসঙ্গিক Home BD Info ব্লগ পোস্টটি বেছে নাও। কেবল তালিকার exact URL দেবে; কোনোটি যথেষ্ট প্রাসঙ্গিক না হলে url খালি দেবে। অনুরোধ:"+topic+"\\nতালিকা:"+json.dumps(brief,ensure_ascii=False))
 for _,post in candidates:
  if ans.get("url")==post["url"]: return post,["Manual request: "+topic]
 return None
def choose(allposts,terms,registry):
 cand=[]
 last_by_post={}
 for x in registry:
  d=dt(x.get("Published At UTC"))
  if d and (x.get("Post ID") not in last_by_post or d>last_by_post[x.get("Post ID")]): last_by_post[x.get("Post ID")]=d
 for p in allposts:
  last=last_by_post.get(p["id"])
  if last and now()-last<timedelta(days=60): continue
  body=BeautifulSoup(p["content"],"html.parser").get_text(" ",strip=True)
  ptk=tok(p["title"]+" "+" ".join(p["labels"])+" "+body[:7000])
  matches=[t for t in terms if ptk&tok(t)]
  if matches: cand.append((len(matches),p,matches))
 cand.sort(key=lambda x:x[0],reverse=True)
 short=cand[:20]
 if not short:return None
 brief=[{"title":p["title"],"url":p["url"],"labels":p["labels"],"matching_trends":m} for _,p,m in short]
 ans=gem("Home BD Info-এর বাংলাদেশি পাঠকদের জন্য চলতি ট্রেন্ডের সঙ্গে সত্যিকারের প্রাসঙ্গিক সর্বোচ্চ ১টি বিদ্যমান ব্লগ পোস্ট বাছাই করো। দুর্বল মিল হলে কিছুই বাছবে না। JSON object-এ url key-তে তালিকার exact URL দাও, না মিললে খালি string দাও। তালিকা:"+json.dumps(brief,ensure_ascii=False))
 for _,p,m in short:
  if ans.get("url")==p["url"]: return p,m
 return None
def assets(p):
 soup=BeautifulSoup(p["content"],"html.parser"); imgs=[]
 for x in soup.find_all("img"):
  u=x.get("src") or x.get("data-src") or ""
  if u.startswith("http") and not any(k in u.lower() for k in ("logo","avatar","icon")) and u not in imgs: imgs.append(u)
 return re.sub(r"\s+"," ",soup.get_text(" ",strip=True))[:13000],imgs[:12]
def plan(p,article,imgs,trend,reg):
 prev=[x.get("Angle","") for x in reg if x.get("Post ID")==p["id"]]
 prev_urls={x.get("Image URL","") for x in reg if x.get("Post ID")==p["id"] and x.get("Image URL","")}
 prompt=("Home BD Info-এর এই বাংলা পোস্ট থেকে সর্বোচ্চ ৩টি আলাদা Facebook visual item নির্ধারণ করো। কনটেন্টে যতগুলো স্বতন্ত্র বিষয় আছে তার বেশি নয়। "
 "type PHOTO_CARD হলে source_images থেকে প্রাসঙ্গিক আসল ছবি বাছবে এবং photo_index 0-based দেবে। ছবি না থাকলে INFOGRAPHIC। "
 "প্রতিটিতে angle,heading,body(২-৩ বাক্য),caption,type,photo_index দাও। ছবির ভিতরে URL নয়। কোনো তথ্য/ফি/তারিখ উদ্ভাবন নয়। আগের angle পুনরাবৃত্তি নয়। "
 "JSON {\"items\":[...]}. title:"+p["title"]+"\ntrend:"+str(trend)+"\narticle:"+article[:9000]+"\nsource_images:"+str(len(imgs))+"\nprevious angles:"+json.dumps(prev,ensure_ascii=False))
 items=gem(prompt).get("items",[])[:3]; clean=[]
 for c in items:
  typ=str(c.get("type","INFOGRAPHIC")).upper(); idx=int(c.get("photo_index",0) or 0)
  if typ not in ("PHOTO_CARD","INFOGRAPHIC") or typ=="PHOTO_CARD" and (not (0<=idx<len(imgs)) or imgs[idx] in prev_urls): typ="INFOGRAPHIC"
  if all(str(c.get(k,"")).strip() for k in ("angle","heading","body")): clean.append({"type":typ,"photo_index":idx,"angle":str(c["angle"]).strip(),"heading":str(c["heading"]).strip(),"body":str(c["body"]).strip(),"caption":str(c.get("caption") or p["title"])})
 return clean
def photo(url):
 r=requests.get(url,headers={"User-Agent":"Mozilla/5.0"},timeout=40); r.raise_for_status()
 im=Image.open(io.BytesIO(r.content)).convert("RGB")
 if im.width<500 or im.height<300: raise RuntimeError("Article photo too small")
 return ImageOps.fit(im,(1080,1350),method=Image.Resampling.LANCZOS)
def photo_card(c,url):
 im=photo(url).convert("RGBA"); ov=Image.new("RGBA",im.size,(0,0,0,0)); d=ImageDraw.Draw(ov)
 d.rectangle((0,0,1080,250),fill=(4,42,32,220)); d.rectangle((0,1000,1080,1350),fill=(4,42,32,230))
 d.rounded_rectangle((55,45,1025,155),radius=24,fill=(248,246,237,245))
 legacy.draw_bn(d,(90,100),"হোম বিডি ইনফো",legacy.font(38,True),(10,62,48),anchor="lm")
 f=legacy.font(56,True); lines=legacy._wrap_bn(d,c["heading"],f,940)
 if len(lines)>3: f=legacy.font(45,True); lines=legacy._wrap_bn(d,c["heading"],f,940)
 y=1030
 for line in lines[:3]: legacy.draw_bn(d,(65,y),line,f,(255,255,255)); y+=65
 bf=legacy.font(27,True)
 for line in legacy._wrap_bn(d,c["body"],bf,940)[:3]: legacy.draw_bn(d,(68,y+5),line,bf,(247,238,210)); y+=40
 legacy.draw_bn(d,(540,1300),"সঠিক তথ্য, সহজ জীবন",legacy.font(27,True),(255,255,255),anchor="mm")
 return Image.alpha_composite(im,ov).convert("RGB")
def image(c,url):
 return photo_card(c,url) if c["type"]=="PHOTO_CARD" else legacy.render({"heading":c["heading"],"body":c["body"]},int(sha(c["angle"])[:4],16)%4+1)
def preview(im,row,p,c):
 if not TG or not CHAT: raise RuntimeError("Telegram approval secrets missing")
 b=io.BytesIO(); im.save(b,format="JPEG",quality=91,optimize=True); b.seek(0)
 kb={"inline_keyboard":[[{"text":"✅ অনুমোদন","callback_data":f"TIMG_APPROVE_{row}"},{"text":"🗓️ সিডিউল","callback_data":f"TIMG_SCHEDULE_{row}"}],[{"text":"🔄 রি-জেনারেট","callback_data":f"TIMG_REGENERATE_{row}"}],[{"text":"⚡ এখনই প্রকাশ","callback_data":f"TIMG_PUBLISHNOW_{row}"},{"text":"❌ বাতিল","callback_data":f"TIMG_REJECT_{row}"}]]}
 r=requests.post(f"https://api.telegram.org/bot{TG}/sendPhoto",data={"chat_id":CHAT,"caption":f"🖼️ Home BD Info Trend Image\n{p['title']}\n{c['type']} — {c['angle']}","reply_markup":json.dumps(kb,ensure_ascii=False)},files={"photo":("homebdinfo.jpg",b,"image/jpeg")},timeout=70); r.raise_for_status()
 if not r.json().get("ok"): raise RuntimeError(str(r.json()))
 return str(r.json()["result"]["message_id"])
def schedule(qrows):
 future=[dt(x.get("Scheduled At UTC")) for x in qrows if dt(x.get("Scheduled At UTC"))]
 t=max([now()+timedelta(minutes=30)]+[x+timedelta(hours=3) for x in future])
 while True:
  bd=t.astimezone(BD); m=bd.hour*60+bd.minute
  if 570<=m<750: bd=bd.replace(hour=12,minute=45,second=0,microsecond=0)
  elif 1110<=m<1305: bd=bd.replace(hour=21,minute=45,second=0,microsecond=0)
  else:return bd.astimezone(timezone.utc)
  t=bd.astimezone(timezone.utc)
def enqueue(q,reg,p,terms,items,imgs):
 old=rows(reg); qrows=rows(q); known={x.get("Content Fingerprint") for x in old+qrows}; afp={x.get("Angle Fingerprint") for x in old+qrows}; n=0
 last=max([dt(x.get("Published At UTC")) for x in old if x.get("Post ID")==p["id"] and dt(x.get("Published At UTC"))] or [None],default=None)
 if last and now()-last<timedelta(days=60): print("60-day post cooldown"); return 0
 for i,c in enumerate(items,1):
  a=sha(p["id"]+"|"+c["type"]+"|"+c["angle"].lower()); f=sha(p["id"]+"|"+c["type"]+"|"+c["heading"].lower()+"|"+c["body"].lower())
  if a in afp or f in known: continue
  u=imgs[c["photo_index"]] if c["type"]=="PHOTO_CARD" else ""; im=image(c,u)
  b=io.BytesIO(); im.save(b,format="JPEG",quality=91,optimize=True); ih=sha(b.getvalue().hex())
  if ih in {x.get("Image SHA256") for x in old}: continue
  task=sha(p["id"]+"|"+a)[:22]; row={"Task ID":task,"Post ID":p["id"],"Post Title":p["title"],"Post URL":p["url"],"Post Updated":p["updated"],"Image Number":i,"Image Type":c["type"],"Scheduled At UTC":schedule(qrows).isoformat(),"Status":"PENDING_APPROVAL","Angle":c["angle"],"Angle Fingerprint":a,"Content Fingerprint":f,"Image URL":u,"Card JSON":json.dumps(c,ensure_ascii=False),"Caption":c["caption"]+"\n\n#HomeBDInfo","Image SHA256":ih,"Attempt Count":0,"Created At UTC":now().isoformat(),"Trend Terms":", ".join(terms)}
  q.append_row([row.get(h,"") for h in QH],value_input_option="USER_ENTERED"); rn=len(q.get_all_values())
  row["Telegram Message ID"]=preview(im,rn,p,c); upd(q,rn,row); qrows.append(row); n+=1
 return n
def recover_previews(q):
 for rn,x in enumerate(rows(q),2):
  if x.get("Status")!="PENDING_APPROVAL" or x.get("Telegram Message ID"): continue
  try:
   c=json.loads(x.get("Card JSON") or "{}"); im=image(c,x.get("Image URL",""))
   p={"title":x.get("Post Title","")}
   x["Telegram Message ID"]=preview(im,rn,p,c); upd(q,rn,x)
  except Exception as e:
   x["Last Error"]="Telegram preview retry: "+str(e)[:700]; upd(q,rn,x)
def regenerate(q,reg):
 for rn,x in enumerate(rows(q),2):
  if x.get("Status")!="REGENERATE_REQUESTED": continue
  try:
   old=json.loads(x.get("Card JSON") or "{}")
   prompt=("এই Facebook visual-এর জন্য একই ব্লগ পোস্টের ভিন্ন, আগে ব্যবহার না করা angle-এ নতুন ডিজাইন কপি তৈরি করো। আগের heading/angle হুবহু বা কাছাকাছি নয়। বাংলা স্বাভাবিক ও সংক্ষিপ্ত হবে; তথ্য উদ্ভাবন নয়। JSON object দাও: angle,heading,body,caption. পুরোনো কার্ড:"+json.dumps(old,ensure_ascii=False)+"; post:"+x.get("Post Title",""))
   fresh=gem(prompt)
   if not all(str(fresh.get(k,"")).strip() for k in ("angle","heading","body")): raise RuntimeError("Gemini returned incomplete replacement")
   c={"type":"INFOGRAPHIC","photo_index":0,"angle":str(fresh["angle"]).strip(),"heading":str(fresh["heading"]).strip(),"body":str(fresh["body"]).strip(),"caption":str(fresh.get("caption") or x.get("Post Title",""))}
   im=image(c,""); b=io.BytesIO(); im.save(b,format="JPEG",quality=91,optimize=True); h=sha(b.getvalue().hex())
   used={z.get("Image SHA256") for z in rows(reg)} | {z.get("Image SHA256") for z in rows(q) if z.get("Task ID")!=x.get("Task ID")}
   if h in used: raise RuntimeError("Replacement image duplicate; retry requested")
   x.update({"Image Type":"INFOGRAPHIC","Image URL":"","Angle":c["angle"],"Angle Fingerprint":sha(x["Post ID"]+"|INFOGRAPHIC|"+c["angle"].lower()),"Content Fingerprint":sha(x["Post ID"]+"|"+c["heading"].lower()+"|"+c["body"].lower()),"Card JSON":json.dumps(c,ensure_ascii=False),"Caption":c["caption"]+"\n\n#HomeBDInfo","Image SHA256":h,"Status":"PENDING_APPROVAL","Telegram Message ID":"","Attempt Count":str(int(x.get("Attempt Count") or 0)+1),"Last Error":""})
   x["Telegram Message ID"]=preview(im,rn,{"title":x.get("Post Title","")},c); upd(q,rn,x)
  except Exception as e:
   x["Status"]="REGENERATE_REQUESTED"; x["Telegram Message ID"]=""; x["Last Error"]="Regenerate retry: "+str(e)[:700]; upd(q,rn,x)
  return True
 return False

def publish(q,reg):
 for rn,x in enumerate(rows(q),2):
  if x.get("Status") not in ("APPROVED","PUBLISH_NOW"): continue
  due=dt(x.get("Scheduled At UTC"))
  if x["Status"]=="APPROVED" and (not due or due>now()): continue
  try:
   c=json.loads(x["Card JSON"]); im=image(c,x.get("Image URL","")); b=io.BytesIO(); im.save(b,format="JPEG",quality=91,optimize=True); h=sha(b.getvalue().hex())
   if h in {z.get("Image SHA256") for z in rows(reg)}: x["Status"]="DUPLICATE_SKIPPED"; upd(q,rn,x); return True
   x["Status"]="PUBLISHING"; x["Attempt Count"]=str(int(x.get("Attempt Count") or 0)+1); upd(q,rn,x)
   _,photo_id,post_id=legacy.fb_publish(im,x.get("Caption",""))
   if x.get("Image Type")=="PHOTO_CARD": legacy.add_first_comment(post_id,x["Post URL"])
   x.update({"Image SHA256":h,"Facebook Photo ID":photo_id,"Facebook Post ID":post_id,"Status":"PUBLISHED","Published At UTC":now().isoformat(),"Last Error":""})
   reg.append_row([x.get("Task ID"),x.get("Post ID"),x.get("Post URL"),x.get("Image Type"),x.get("Angle"),x.get("Angle Fingerprint"),x.get("Content Fingerprint"),h,post_id,now().isoformat(),x.get("Trend Terms",""),x.get("Image URL","")],value_input_option="USER_ENTERED")
  except Exception as e: x["Status"]="VERIFY_REQUIRED"; x["Last Error"]=str(e)[:900]
  upd(q,rn,x); return True
 return False
def main():
 ss=connect(); q=sheet(ss,Q,QH); reg=sheet(ss,R,RH); st=sheet(ss,S,SH)
 recover_previews(q)
 # Manual requests bypass the six-hour gate but never change last_scan.
 manual_request=os.environ.get("MANUAL_REQUEST","").strip().lower() in ("1","true","yes")
 manual_topic=os.environ.get("MANUAL_TOPIC","").strip()
 if manual_request:
  ps=posts()
  selected=choose_manual(ps,manual_topic,rows(reg),rows(q))
  if not selected:
   raise RuntimeError("Manual image request did not match a suitable Home BD Info post: "+(manual_topic or "trend selection returned no match"))
  post,matched=selected
  article,imgs=assets(post)
  planitems=plan(post,article,imgs,matched,rows(reg))
  count=enqueue(q,reg,post,matched,planitems,imgs)
  print(f"MANUAL image request: selected {post['title']}; queued {count} images. Automatic last_scan was not changed.")
  return
 if regenerate(q,reg): return
 if publish(q,reg): return
 state={x["Key"]:x.get("Value","") for x in rows(st)}; last=dt(state.get("last_scan"))
 if last and now()-last<timedelta(hours=6): print("Next trend scan is not due."); return
 terms=trends(); ps=posts(); selected=choose(ps,terms,rows(reg))
 if not selected:
  print("No sufficiently relevant trend-linked post; no images created.")
  st.update("A2:B2",[["last_scan",now().isoformat()]],value_input_option="USER_ENTERED"); return
 post,matched=selected; article,imgs=assets(post)
 planitems=plan(post,article,imgs,matched,rows(reg)); count=enqueue(q,reg,post,matched,planitems,imgs)
 st.update("A2:B2",[["last_scan",now().isoformat()]],value_input_option="USER_ENTERED")
 print(f"Scanned {len(ps)} posts and {len(terms)} trends; selected {post['title']}; queued {count} images.")
if __name__=="__main__": main()
