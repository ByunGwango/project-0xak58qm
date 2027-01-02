#!/usr/bin/env python3
"""VOMEDIA video relay: Bilibili/IA manifest -> download on Actions -> upload to HF VOMEDIA.
No media committed to GitHub; no artifacts. One target repo: VoiceOfML/VOMEDIA.
"""
import argparse, json, os, random, re, shutil, subprocess, sys, time, urllib.parse
from pathlib import Path
import requests
from huggingface_hub import CommitOperationAdd, HfApi

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
HF_REPO = os.environ.get('HF_REPO', 'VoiceOfML/VOMEDIA')
HF_TOKEN = os.environ.get('HF_TOKEN', '')
DRY = os.environ.get('DRY_RUN', '').lower() in ('1','true','yes','on')

def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)

def ffprobe_dur(path):
    exe = shutil.which('ffprobe')
    if not exe: return None
    try:
        out = subprocess.check_output([exe,'-v','error','-show_entries','format=duration','-of','default=nw=1:nk=1',path], timeout=60).decode().strip()
        return float(out)
    except Exception:
        return None

class Bili:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({'User-Agent': UA})
        r = self.s.get('https://www.bilibili.com/', timeout=(15,30))
        log('BILI_HOME', r.status_code, 'cookies', list(self.s.cookies.keys()))

    def refresh(self):
        try:
            self.s.cookies.clear()
            self.s.get('https://www.bilibili.com/', timeout=(15,30))
        except Exception:
            pass

    def api(self, path, params):
        h = {'Referer':'https://www.bilibili.com/'}
        last = None
        for i in range(6):
            try:
                r = self.s.get('https://api.bilibili.com'+path, params=params, headers=h, timeout=(15,30))
                try:
                    return r.json()
                except Exception:
                    last = 'non-json status=%s body=%r' % (r.status_code, r.text[:100])
                    log('API_NONJSON', path, last)
                    self.refresh()
            except Exception as e:
                last = repr(e); log('API_ERR', path, last[:180])
            if i < 5: time.sleep(2 + i)
        return {'code': -1, 'message': last}

    def get_video(self, bvid):
        v = self.api('/x/web-interface/view', {'bvid': bvid})
        if v.get('code') != 0:
            raise RuntimeError('view failed %s %s' % (v.get('code'), str(v.get('message'))[:120]))
        d = v.get('data') or {}
        pages = d.get('pages') or []
        if not pages:
            raise RuntimeError('no pages in view')
        total = sum(int(p.get('duration') or 0) for p in pages)
        dur = total or int(d.get('duration') or 0)
        return d, pages, dur

    def get_play(self, bvid, cid, qn=80):
        p = self.api('/x/player/playurl', {'bvid': bvid, 'cid': cid, 'qn': int(qn), 'fnval': 1, 'fourk': 1})
        if p.get('code') != 0:
            raise RuntimeError('playurl failed %s %s' % (p.get('code'), str(p.get('message'))[:120]))
        pd = p.get('data') or {}
        durl = pd.get('durl') or []
        if not durl:
            raise RuntimeError('no durl')
        if len(durl) != 1:
            raise RuntimeError('durl segments=%d (not handled)' % len(durl))
        return pd, durl[0]

    def _download_segment(self, bvid, cid, out_path, qn=80, label=''):
        tmp = str(out_path) + '.part'
        last_err = None
        seg = None; pd = None
        for attempt in range(12):
            try:
                if seg is None or attempt in (4, 8):
                    pd, seg = self.get_play(bvid, cid, qn)
                    if label:
                        log('PLAY', bvid, label, 'attempt', attempt, 'quality', pd.get('quality'),
                            'size_MB', round(int(seg.get('size') or 0)/2**20,1), 'length', seg.get('length'))
                urls = []
                for u in [seg.get('url')] + list(seg.get('backup_url') or []):
                    if u and u not in urls: urls.append(u)
                url = urls[attempt % len(urls)]
                size = int(seg.get('size') or 0)
                cur = os.path.getsize(tmp) if os.path.exists(tmp) else 0
                if size and cur >= size:
                    break
                h = {'User-Agent': UA, 'Referer': 'https://www.bilibili.com/', 'Accept': '*/*'}
                if cur > 0:
                    h['Range'] = 'bytes=%d-' % cur
                with self.s.get(url, headers=h, stream=True, timeout=(20,300)) as r:
                    if r.status_code == 416 and size and cur >= size:
                        break
                    if r.status_code not in (200,206):
                        raise RuntimeError('HTTP %s' % r.status_code)
                    if r.status_code == 200 and cur > 0:
                        cur = 0
                    mode = 'ab' if cur > 0 else 'wb'
                    total = cur
                    with open(tmp, mode) as f:
                        for chunk in r.iter_content(1024*1024):
                            if not chunk: continue
                            f.write(chunk); total += len(chunk)
                    cur = total
                if size and cur >= size:
                    if abs(cur - size) > max(1024*1024, size*0.02):
                        raise RuntimeError('size mismatch %d vs %d' % (cur, size))
                    break
                raise RuntimeError('short read %d / %d' % (cur, size))
            except Exception as e:
                last_err = e
                log('DL_RETRY', bvid, label, attempt, repr(e)[:200], 'have', os.path.getsize(tmp) if os.path.exists(tmp) else 0)
                if 'HTTP 404' in str(e) and qn > 32:
                    log('QN_FALLBACK', bvid, label, qn, '-> 32')
                    qn = 32
                    seg = None
                if attempt < 11:
                    time.sleep(min(3 + attempt*1.5, 12))
                    if attempt in (5, 9): seg = None
        else:
            raise RuntimeError('download failed after retries: %s' % repr(last_err)[:200])
        if not os.path.exists(tmp):
            raise RuntimeError('no temp file after download')
        head = open(tmp,'rb').read(16)
        if b'ftyp' not in head and not head.startswith(b'\x1aE\xdf\xa3'):
            raise RuntimeError('not mp4/mkv header %r' % head[:12])
        os.replace(tmp, out_path)
        return {'dur_api': None, 'quality': pd.get('quality') if pd else None, 'size': os.path.getsize(out_path), 'cid': cid}

    def _concat_pages(self, page_files, out_path):
        ff = shutil.which('ffmpeg')
        if not ff:
            raise RuntimeError('ffmpeg not found for multi-page merge')
        lst = str(out_path) + '.concat.txt'
        with open(lst, 'w', encoding='utf-8') as f:
            for p in page_files:
                f.write("file '%s'\n" % str(p).replace("'", "'\\''"))
        cmds = [
            [ff, '-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', '-movflags', '+faststart', str(out_path)],
            [ff, '-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', lst, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', str(out_path)],
        ]
        last = None
        for ci, cmd in enumerate(cmds):
            try:
                if os.path.exists(out_path): os.unlink(out_path)
                r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3600)
                if r.returncode != 0:
                    raise RuntimeError('ffmpeg rc=%s %s' % (r.returncode, r.stderr.decode('utf-8','replace')[-300:]))
                if not os.path.exists(out_path) or os.path.getsize(out_path) < 1024:
                    raise RuntimeError('ffmpeg output missing/empty')
                log('MERGE_OK', 'copy' if ci==0 else 'reencode', os.path.getsize(out_path))
                return
            except Exception as e:
                last = e
                log('MERGE_RETRY', 'copy' if ci==0 else 'reencode', repr(e)[:260])
        raise RuntimeError('merge failed: %s' % repr(last)[:260])

    def download(self, bvid, out_path, qn=80):
        d, pages, dur = self.get_video(bvid)
        log('VIEW', bvid, '|', str(d.get('title'))[:80], '| pages', len(pages), '| dur', dur, 'cid', pages[0].get('cid'))
        if len(pages) == 1:
            cid = pages[0].get('cid') or d.get('cid')
            meta = self._download_segment(bvid, cid, out_path, qn)
            meta.update({'dur_api': dur, 'vtitle': d.get('title'), 'cid': cid, 'pages': 1})
            return meta
        page_files = []
        cids = []
        for pi, p in enumerate(pages, 1):
            cid = p.get('cid')
            if not cid:
                raise RuntimeError('page %d missing cid' % pi)
            part = Path(str(out_path) + '.p%03d' % pi)
            log('PAGE', bvid, pi, '/', len(pages), 'cid', cid, 'part', str(p.get('part'))[:60], 'dur', p.get('duration'))
            meta_p = self._download_segment(bvid, cid, part, qn, label='p%d' % pi)
            page_files.append(part); cids.append(cid)
            log('PAGE_OK', bvid, pi, '/', len(pages), 'size', meta_p['size'])
        try:
            self._concat_pages(page_files, out_path)
        finally:
            for p in page_files:
                try: os.unlink(p)
                except Exception: pass
        total = os.path.getsize(out_path)
        return {'dur_api': dur, 'quality': None, 'size': total, 'vtitle': d.get('title'),
                'cid': cids[0], 'pages': len(pages), 'page_cids': cids}


def _valid_header(path):
    head = open(path, 'rb').read(16)
    if not head:
        return False
    if b'ftyp' in head or head.startswith(b'\x1aE\xdf\xa3'):
        return True
    if head[:3] == b'ID3' or head[:2] in (b'\xff\xfb', b'\xff\xf3'):
        return True
    if head[:4] == b'OggS' or head[:4] == b'RIFF' or head[:4] == b'FLV' or head[:4] == b'\x1a\x45\xdf\xa3':
        return True
    return False


def download_direct(url, out_path, bili):
    if not url:
        raise RuntimeError('direct source missing url')
    tmp = str(out_path) + '.part'
    last_err = None
    for attempt in range(10):
        try:
            cur = os.path.getsize(tmp) if os.path.exists(tmp) else 0
            h = {'User-Agent': UA, 'Accept': '*/*', 'Referer': 'https://www.bilibili.com/'}
            if cur > 0:
                h['Range'] = 'bytes=%d-' % cur
            kw = {}
            if bili is not None:
                r = bili.s.get(url, headers=h, stream=True, timeout=(20, 300), allow_redirects=True)
                close_cm = r
            else:
                import requests as _rq
                r = _rq.get(url, headers=h, stream=True, timeout=(20, 300), allow_redirects=True)
                close_cm = r
            with close_cm as r:
                if r.status_code == 416 and cur > 0:
                    break
                if r.status_code not in (200, 206):
                    raise RuntimeError('HTTP %s' % r.status_code)
                if r.status_code == 200 and cur > 0:
                    cur = 0
                mode = 'ab' if cur > 0 else 'wb'
                total = cur
                with open(tmp, mode) as f:
                    for chunk in r.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        f.write(chunk); total += len(chunk)
                cl = r.headers.get('Content-Length')
                if cl and cl.isdigit() and attempt < 3:
                    expect = int(cl) + cur if r.status_code == 206 else int(cl)
                    if total < expect - max(1024 * 1024, expect * 0.01):
                        raise RuntimeError('short read %d / %d' % (total, expect))
            break
        except Exception as e:
            last_err = e
            log('DIRECT_RETRY', attempt, repr(e)[:180], 'have', os.path.getsize(tmp) if os.path.exists(tmp) else 0)
            if attempt < 9:
                time.sleep(min(3 + attempt * 2, 15))
    else:
        raise RuntimeError('direct download failed: %s' % repr(last_err)[:200])
    if not os.path.exists(tmp):
        raise RuntimeError('no temp file after download')
    if not _valid_header(tmp):
        head = open(tmp, 'rb').read(12)
        raise RuntimeError('not video header %r' % head)
    os.replace(tmp, out_path)
    total = os.path.getsize(out_path)
    if total < 1024:
        raise RuntimeError('file too small %d' % total)
    return {'dur_api': None, 'quality': None, 'size': total, 'vtitle': 'direct', 'cid': None}


def download_ytdlp(url, out_path):
    ytdlp = shutil.which('yt-dlp') or shutil.which('youtube-dl')
    if not ytdlp:
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', 'yt-dlp'], timeout=300, check=False)
        ytdlp = shutil.which('yt-dlp')
    if not ytdlp:
        raise RuntimeError('yt-dlp not available')
    last_err = None
    for attempt in range(3):
        try:
            cmd = [ytdlp, '-f', 'mp4/best', '--no-part', '--no-playlist', '--retries', '5', '--fragment-retries', '5',
                   '--socket-timeout', '30', '--extractor-args', 'youtube:player_client=android,ios,tv_embedded,web_safari',
                   '-o', str(out_path) + '.ytdl', url]
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5400)
            if r.returncode != 0:
                raise RuntimeError('yt-dlp rc=%s %s' % (r.returncode, r.stderr.decode('utf-8', 'replace')[-300:]))
            break
        except Exception as e:
            last_err = e
            log('YTDLP_RETRY', attempt, repr(e)[:200])
            time.sleep(5 + attempt * 5)
    else:
        raise RuntimeError('yt-dlp failed: %s' % repr(last_err)[:200])
    # find produced file
    cand = None
    for ext in ('.ytdl', '.ytdl.mp4', '.mp4', ''):
        p = str(out_path) + ext if ext else str(out_path)
        if os.path.exists(p) and os.path.getsize(p) > 1024:
            cand = p; break
    if not cand:
        raise RuntimeError('yt-dlp produced no file')
    if cand != str(out_path):
        os.replace(cand, str(out_path))
    if not _valid_header(out_path):
        head = open(out_path, 'rb').read(12)
        raise RuntimeError('yt-dlp output bad header %r' % head)
    total = os.path.getsize(out_path)
    return {'dur_api': None, 'quality': None, 'size': total, 'vtitle': 'ytdlp', 'cid': None}



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--shard-index', type=int, default=0)
    ap.add_argument('--shard-count', type=int, default=1)
    args = ap.parse_args()
    manifest = json.load(open(args.manifest, encoding='utf-8'))
    items = manifest.get('items', manifest if isinstance(manifest, list) else [])
    if args.shard_count and args.shard_count > 1:
        items = [it for i, it in enumerate(items) if i % args.shard_count == args.shard_index]
    if args.limit: items = items[:args.limit]
    log('MANIFEST', args.manifest, 'items', len(items), 'repo', HF_REPO)
    api = HfApi(token=HF_TOKEN, endpoint=os.environ.get('HF_ENDPOINT','https://huggingface.co'))
    # precheck remote destination paths
    dsts = [it['dst'] for it in items]
    existing = set()
    try:
        for i in range(0, len(dsts), 40):
            res = api.get_paths_info(repo_id=HF_REPO, paths=dsts[i:i+40], repo_type='dataset')
            for x in res:
                existing.add(x.path)
    except Exception as e:
        log('PRECHECK_WARN', repr(e)[:200])
    bili = Bili() if any(it.get('source','bilibili')=='bilibili' for it in items) else None
    tmpdir = Path('/tmp/vomedia_relay'); tmpdir.mkdir(exist_ok=True)
    results = []
    ok = 0; fail = 0; skipped = 0
    for idx, it in enumerate(items, 1):
        title = it.get('title',''); year = it.get('year',''); dst = it['dst']; bvid = it.get('bvid')
        log('ITEM', idx, '/', len(items), title, year, bvid, '->', dst)
        if dst in existing:
            log('SKIP_EXISTS', dst); skipped += 1
            results.append({'title':title,'year':year,'bvid':bvid,'dst':dst,'status':'skip_exists'})
            continue
        try:
            local = tmpdir / ('%03d.mp4' % idx)
            source = it.get('source', 'bilibili')
            if source == 'bilibili':
                meta = bili.download(bvid, local, qn=int(it.get('qn') or os.environ.get('VIDEO_QN','80')))
            elif source == 'direct':
                meta = download_direct(it.get('url'), local, bili)
            elif source in ('youtube', 'ytdlp', 'dailymotion'):
                meta = download_ytdlp(it.get('url') or bvid, local)
            else:
                raise RuntimeError('unsupported source %r' % source)
            dur = ffprobe_dur(local)
            if dur:
                meta['dur_ffprobe'] = dur
                log('FFPROBE', bvid, round(dur,1), 'api', meta['dur_api'])
            min_sec = int(it.get('min_sec') or 0)
            if min_sec and dur and dur < min_sec:
                raise RuntimeError('duration %.1f < min_sec %d' % (dur, min_sec))
            if min_sec and not dur and meta['dur_api'] < min_sec:
                raise RuntimeError('api duration %d < min_sec %d' % (meta['dur_api'], min_sec))
            if DRY:
                log('DRY_OK', bvid, meta)
                results.append({'title':title,'year':year,'bvid':bvid,'dst':dst,'status':'dry_ok',**meta})
                ok += 1
                try: local.unlink()
                except Exception: pass
                continue
            op = CommitOperationAdd(path_in_repo=dst, path_or_fileobj=str(local))
            commit = None
            for attempt in range(8):
                try:
                    commit = api.create_commit(repo_id=HF_REPO, repo_type='dataset', revision='main',
                        operations=[op], commit_message=(os.environ.get('COMMIT_PREFIX','VOMEDIA 49-76 老电影补全') + ': %s (%s)' % (title, year)),
                        num_threads=4)
                    break
                except Exception as e:
                    log('UPLOAD_RETRY', bvid, attempt, repr(e)[:220])
                    if attempt == 7: raise
                    time.sleep(4 + 3*attempt + random.random()*2)
            oid = getattr(commit, 'oid', str(commit))
            # verify remote (retry for eventual consistency)
            rsize = None
            for j in range(4):
                vinfo = api.get_paths_info(repo_id=HF_REPO, paths=[dst], repo_type='dataset')
                if vinfo:
                    rsize = getattr(vinfo[0], 'size', None); break
                time.sleep(2)
            log('UPLOAD_OK', bvid, dst, 'local_size', meta['size'], 'remote_size', rsize, 'commit', oid)
            if rsize is not None and int(rsize) != int(meta['size']):
                raise RuntimeError('remote size mismatch %s vs %s' % (rsize, meta['size']))
            results.append({'title':title,'year':year,'bvid':bvid,'dst':dst,'status':'uploaded','commit':oid,'remote_size':rsize,**meta})
            ok += 1
            try: local.unlink()
            except Exception: pass
        except Exception as e:
            fail += 1
            log('ITEM_FAIL', title, year, bvid, repr(e)[:300])
            results.append({'title':title,'year':year,'bvid':bvid,'dst':dst,'status':'error','error':repr(e)[:300]})
            try: (tmpdir / ('%03d.mp4.part' % idx)).unlink()
            except Exception: pass
    summary = {'repo':HF_REPO,'total':len(items),'ok':ok,'fail':fail,'skipped':skipped,'results':results,
               'time':time.strftime('%Y-%m-%d %H:%M:%S')}
    print('VIDEO_RELAY_SUMMARY='+json.dumps(summary,ensure_ascii=False,separators=(',',':')))
    log('DONE ok',ok,'fail',fail,'skip',skipped)
    if fail: sys.exit(2)

if __name__ == '__main__':
    main()
