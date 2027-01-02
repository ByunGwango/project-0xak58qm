import sys,json,urllib.request,urllib.parse
q=sys.argv[1]
url="https://api.dailymotion.com/videos?"+urllib.parse.urlencode({"search":q,"fields":"id,title,duration,url","limit":15})
print("URL",url)
try:
 with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=30) as r:
  b=r.read().decode("utf-8","replace")
 print("LEN",len(b)); print(b[:4000])
except Exception as e: print("ERR",repr(e))
# also try search page
url2="https://www.dailymotion.com/search/"+urllib.parse.quote(q)+"/videos"
try:
 with urllib.request.urlopen(urllib.request.Request(url2,headers={"User-Agent":"Mozilla/5.0"}),timeout=30) as r:
  b=r.read().decode("utf-8","replace")
 print("PAGELEN",len(b)); print("XID",b.count("xid"),b[:500])
except Exception as e: print("PAGEERR",repr(e))
