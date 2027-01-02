import sys,json,subprocess,urllib.parse
q=sys.argv[1]
url="https://www.dailymotion.com/search/"+urllib.parse.quote(q)+"/videos"
r=subprocess.run(["yt-dlp","--flat-playlist","--dump-json","--playlist-end","15",url],capture_output=True,text=True,timeout=120)
print("RC",r.returncode)
for line in r.stdout.splitlines():
 try:
  o=json.loads(line)
  print(json.dumps({"id":o.get("id"),"title":o.get("title"),"duration":o.get("duration"),"url":o.get("url")},ensure_ascii=False))
 except Exception: pass
print("ERR",r.stderr[-500:])
