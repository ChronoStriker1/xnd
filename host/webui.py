"""Lightweight dependency-free Web UI and JSON API for XND library, telemetry, cheats, and metadata."""

import base64
import gzip
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import zlib

import cheats as cheats_mod
import library

MAX_BODY_BYTES = 7 * 1024 * 1024  # allows up to 5 MiB base64-encoded cover/patch + JSON fields
TITLE_ID_RE = re.compile(r"^[0-9A-Fa-f]{8}$")
SAFE_PATCH_RE = re.compile(r"^[A-Za-z0-9 _.-]{1,96}\.(ips|bps)$", re.IGNORECASE)


def bgra_to_bmp(bgra, width=library.COVER_WIDTH, height=library.COVER_HEIGHT):
    """Wrap raw top-down BGRA pixels in a 32-bit Windows BMP header (zero external deps)."""
    if len(bgra) != width * height * 4:
        return b""
    try:
        bgra = bgra[:]
    except OSError:
        return b""
    file_size = 54 + len(bgra)
    # Negative height indicates top-down scanline order.
    header = struct.pack(
        "<2sIHHI IiiHHIIIIII",
        b"BM", file_size, 0, 0, 54,
        40, width, -height, 1, 32, 0, len(bgra), 2835, 2835, 0, 0,
    )
    return header + bgra


def accepts_gzip(header):
    for item in header.lower().split(","):
        coding, _, weight = item.partition(";")
        if coding.strip() == "gzip":
            return not re.fullmatch(r"\s*q\s*=\s*0(\.0*)?\s*", weight)
    return False


def web_cover(game):
    body = game.cover_file
    if body.startswith(b"\xff\xd8\xff"):
        kind = "image/jpeg"
    elif body.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "image/png"
    else:
        kind, body = "image/bmp", bgra_to_bmp(game.cover)
    return kind, body, f"{zlib.crc32(body):08x}"


def game_to_dict(game, metadata, cheats_by_title=None):
    info = game.info
    override = metadata.override_for(game.serial, game.path.name) if metadata else {}
    fmt = getattr(game, "format", "ISO")
    cheat_list = cheats_by_title.get(game.title_id, []) if cheats_by_title else []
    return {
        "volume": game.volume,
        "title_id": f"{game.title_id:08X}",
        "serial": game.serial,
        "file": game.path.name,
        "format": fmt,
        "convertible": fmt == "ISO",
        "disc_group": getattr(game, "disc_group", ""),
        "disc_num": getattr(game, "disc_num", 0),
        "disc_total": getattr(game, "disc_total", 0),
        "cheat_count": len(cheat_list),
        "xbe_title": game.xbe_title,
        "size": game.size,
        "title": info.title,
        "region": info.region,
        "release_date": info.release_date,
        "developer": info.developer,
        "publisher": info.publisher,
        "genre": info.genre,
        "summary": info.summary,
        "sources": list(info.sources),
        "has_cover": bool(game.cover),
        "cover_version": web_cover(game)[2] if game.cover else "",
        "override": override,
    }


class _ConvertManager:
    """Single-job background .iso -> .zar converter with verification."""

    def __init__(self, zar_out_dir=None, reload_library=None, log=None):
        self._lock = threading.Lock()
        self.zar_out_dir = Path(zar_out_dir) if zar_out_dir else None
        self.reload_library = reload_library
        self.log = log
        self._state = {
            "running": False,
            "volume": None,
            "file": "",
            "output": "",
            "stage": "idle",
            "verified": False,
            "src_size": 0,
            "dst_size": 0,
            "error": "",
            "finished_at": 0.0,
        }

    def snapshot(self):
        with self._lock:
            return dict(self._state)

    def start(self, game):
        if getattr(game, "format", "") != "ISO" or not game.path.is_file():
            raise ValueError("only .iso/.xiso files can be converted to .zar")
        with self._lock:
            if self._state["running"]:
                raise RuntimeError("a conversion job is already running")
            if os.access(game.path.parent, os.W_OK):
                out_path = game.path.with_suffix(".zar")
            elif self.zar_out_dir is not None:
                self.zar_out_dir.mkdir(parents=True, exist_ok=True)
                out_path = self.zar_out_dir / (game.path.stem + ".zar")
            else:
                raise OSError("library directory is read-only and no --zar-out directory is configured")
            self._state = {
                "running": True,
                "volume": game.volume,
                "file": game.path.name,
                "output": str(out_path),
                "stage": "converting",
                "verified": False,
                "src_size": game.path.stat().st_size,
                "dst_size": 0,
                "error": "",
                "finished_at": 0.0,
            }

        def worker():
            try:
                import zar_convert
                with zar_convert.partial_file(out_path) as partial:
                    zar_convert.write_archive(game.path, partial)
                    with self._lock:
                        self._state["stage"] = "verifying"
                        self._state["dst_size"] = partial.stat().st_size
                    files_ok = zar_convert.verify(game.path, partial)
                with self._lock:
                    self._state["running"] = False
                    self._state["stage"] = f"done ({files_ok} files verified)"
                    self._state["verified"] = True
                    self._state["finished_at"] = time.time()
                if self.log:
                    self.log({"event": "zar-converted", "source": game.path.name, "output": str(out_path),
                              "files": files_ok, "dst_size": out_path.stat().st_size})
                if self.reload_library:
                    self.reload_library()
            except Exception as exc:
                with self._lock:
                    self._state["running"] = False
                    self._state["stage"] = "failed"
                    self._state["error"] = str(exc)
                    self._state["finished_at"] = time.time()
                if self.log:
                    self.log({"event": "zar-convert-error", "source": game.path.name, "error": str(exc)})

        threading.Thread(target=worker, daemon=True).start()
        return self.snapshot()


HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>XND Console &amp; Library Manager</title>
<style>
:root{
  --bg:#0d1310;--panel:#141d18;--card:#19251e;--border:#26382d;
  --accent:#7ed321;--accent-dim:#4c8314;--text:#e6efe9;--muted:#8ea396;
  --warn:#f5a623;--err:#e55353;--blue:#4ea8de;
}
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--text)}
header{position:sticky;top:0;z-index:10;background:rgba(13,19,16,.95);backdrop-filter:blur(8px);
  border-bottom:1px solid var(--border);padding:12px 18px;display:flex;flex-wrap:wrap;gap:10px;align-items:center}
h1{margin:0;font-size:18px;letter-spacing:.4px;display:flex;align-items:center;gap:8px}
.logo{color:var(--accent);font-weight:800}
.pill{font-size:12px;padding:3px 8px;border-radius:999px;background:var(--card);border:1px solid var(--border);color:var(--muted)}
.pill.live{border-color:var(--accent-dim);color:var(--accent)}
.pill.warn{border-color:#705116;color:var(--warn)}
.pill.blue{border-color:#265470;color:var(--blue)}
.controls{display:flex;flex-wrap:wrap;gap:8px;margin-left:auto;align-items:center}
input[type=text],input[type=search],textarea,select{
  background:#0f1713;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:7px 10px;font:inherit;font-size:14px}
input:focus,textarea:focus,select:focus{outline:none;border-color:var(--accent)}
button{background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:6px;
  padding:7px 12px;font:inherit;font-size:13px;font-weight:600;cursor:pointer}
button:hover{border-color:var(--accent)}
button.primary{background:var(--accent);color:#0b120d;border-color:var(--accent)}
button.primary:hover{filter:brightness(1.08)}
button.danger{color:var(--err);border-color:#532626}
button.danger:hover{background:#2a1414}
button:disabled{opacity:.5;cursor:wait}
.telemetry{margin:12px 18px 0;background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:10px 14px;display:flex;flex-direction:column;gap:8px}
.tel-row{display:flex;flex-wrap:wrap;gap:12px;align-items:center;font-size:13px}
.tel-stat{display:flex;flex-direction:column}
.tel-stat small{font-size:10px;text-transform:uppercase;color:var(--muted);letter-spacing:.5px}
.tel-stat strong{font-size:13px}
.traces{background:#0a0f0c;border:1px solid var(--border);border-radius:6px;padding:8px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px;max-height:150px;overflow:auto;display:none}
.traces.open{display:block}
.trace-line{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#b8c7be;line-height:1.45}
.trace-line.err{color:var(--err)}
.tabs{display:flex;gap:6px;padding:10px 18px 0;flex-wrap:wrap}
.tab{padding:5px 11px;border-radius:999px;font-size:12px;background:var(--panel);border:1px solid var(--border);cursor:pointer;color:var(--muted)}
.tab.active{background:var(--accent-dim);border-color:var(--accent);color:#fff}
main{padding:14px 18px 40px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(275px,1fr));gap:12px}
.card{display:flex;gap:12px;background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:10px;
  cursor:pointer;transition:border-color .15s,transform .12s}
.card[hidden]{display:none}
.card:hover{border-color:var(--accent);transform:translateY(-1px)}
.thumb{width:64px;height:90px;flex:0 0 64px;border-radius:5px;background:#0a0f0c;border:1px solid var(--border);
  object-fit:contain;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:11px;text-align:center}
.meta{min-width:0;flex:1;display:flex;flex-direction:column;gap:3px}
.title{font-weight:700;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sub{font-size:12px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.badges{display:flex;flex-wrap:wrap;gap:4px;margin-top:auto;padding-top:4px}
.badge{font-size:10px;padding:2px 6px;border-radius:4px;background:#0f1713;border:1px solid var(--border);color:var(--muted);text-transform:uppercase}
.badge.ov{border-color:var(--accent-dim);color:var(--accent)}
.badge.miss{border-color:#705116;color:var(--warn)}
.badge.fmt{border-color:#265470;color:var(--blue)}
.toast{position:fixed;bottom:16px;right:16px;z-index:50;background:var(--card);border:1px solid var(--accent);
  padding:10px 14px;border-radius:8px;font-size:13px;box-shadow:0 8px 24px rgba(0,0,0,.5);display:none}
.modal-bg{position:fixed;inset:0;background:rgba(0,0,0,.72);z-index:30;display:none;align-items:center;justify-content:center;padding:16px}
.modal-bg.open{display:flex}
.modal{background:var(--panel);border:1px solid var(--border);border-radius:12px;max-width:1000px;width:100%;
  max-height:92vh;overflow:auto;display:flex;flex-direction:column}
.modal-head{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid var(--border);position:sticky;top:0;background:var(--panel);z-index:2;flex-wrap:wrap}
.modal-head h2{margin:0;font-size:17px;flex:1}
.modal-tabs{display:flex;gap:6px;padding:10px 18px 0;border-bottom:1px solid var(--border)}
.mtab{padding:7px 14px;border:none;border-bottom:2px solid transparent;border-radius:0;background:transparent;color:var(--muted)}
.mtab.active{color:var(--accent);border-bottom-color:var(--accent)}
.modal-body{display:grid;grid-template-columns:1fr 1fr;gap:18px;padding:16px 18px}
.modal-single{padding:16px 18px;display:none;flex-direction:column;gap:14px}
@media(max-width:780px){.modal-body{grid-template-columns:1fr}}
.section-title{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.7px;color:var(--accent);margin:0 0 10px}
.search-row{display:flex;gap:8px;margin-bottom:8px}
.search-row input{flex:1}
.results{display:flex;flex-direction:column;gap:8px;max-height:460px;overflow:auto}
.res{display:flex;gap:10px;background:var(--card);border:1px solid var(--border);border-radius:8px;padding:8px;align-items:flex-start}
.res img{width:54px;height:76px;object-fit:contain;border-radius:4px;background:#0a0f0c;flex:0 0 54px}
.res-info{flex:1;min-width:0}
.res-name{font-weight:700;font-size:13px}
.res-sub{font-size:11px;color:var(--muted);margin:2px 0 4px}
.res-sum{font-size:11px;color:#b8c7be;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.form-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.field{display:flex;flex-direction:column;gap:3px}
.field.full{grid-column:1/-1}
.field label{font-size:11px;color:var(--muted)}
textarea{resize:vertical;min-height:84px}
textarea.code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;min-height:170px}
.cover-row{display:flex;gap:12px;align-items:center;margin-bottom:10px;background:var(--card);padding:10px;border-radius:8px;border:1px solid var(--border)}
.cover-row img{width:72px;height:102px;object-fit:contain;background:#0a0f0c;border-radius:4px;border:1px solid var(--border)}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.note{font-size:12px;color:var(--muted)}
.cheat-item{display:flex;align-items:center;gap:10px;background:var(--card);border:1px solid var(--border);border-radius:8px;padding:8px 10px}
</style>
</head>
<body>
<header>
  <h1><span class="logo">XND</span> Library &amp; Console</h1>
  <span id="countPill" class="pill">Loading…</span>
  <span id="statePill" class="pill">…</span>
  <span id="convertPill" class="pill blue" style="display:none"></span>
  <div class="controls">
    <input id="filterInput" type="search" placeholder="Filter title, serial, filename…" style="width:240px">
    <button id="rescanBtn" onclick="rescanLibrary()">Rescan Library</button>
  </div>
</header>

<section class="telemetry" id="telemetryBox">
  <div class="tel-row">
    <span id="telStatus" class="pill">Console: Idle</span>
    <div class="tel-stat"><small>Active Game</small><strong id="telGame">—</strong></div>
    <div class="tel-stat"><small>Streamed</small><strong id="telReads">0 reads / 0 MB</strong></div>
    <div class="tel-stat"><small>Throughput</small><strong id="telRate">0.0 MB/s</strong></div>
    <div class="tel-stat"><small>Virtual NIC</small><strong id="telVnic">idle</strong></div>
    <div class="tel-stat"><small>Resends / Err</small><strong id="telErr">0 / 0</strong></div>
    <button style="margin-left:auto" onclick="toggleTraces()">Live Traces</button>
  </div>
  <div class="traces" id="traceBox"></div>
</section>

<div class="tabs" id="tabs">
  <button class="tab active" data-mode="all">All</button>
  <button class="tab" data-mode="no-igdb">No IGDB Match</button>
  <button class="tab" data-mode="no-cover">Missing Cover</button>
  <button class="tab" data-mode="cheats">Has Cheats</button>
  <button class="tab" data-mode="multidisc">Multi-Disc</button>
  <button class="tab" data-mode="dupes">Shared Title ID</button>
  <button class="tab" data-mode="overridden">Overridden</button>
</div>
<main><div class="grid" id="grid"></div></main>

<div class="modal-bg" id="modalBg" onclick="if(event.target===this)closeModal()">
  <div class="modal">
    <div class="modal-head">
      <h2 id="mTitle">Edit Game</h2>
      <span id="mSerial" class="pill"></span>
      <span id="mFormat" class="pill blue"></span>
      <button id="convertBtn" style="display:none" onclick="startConvert()">Convert ISO → ZAR</button>
      <button onclick="closeModal()">Close</button>
    </div>
    <div class="modal-tabs">
      <button class="mtab active" id="mtabMeta" onclick="setModalTab('meta')">Metadata &amp; IGDB</button>
      <button class="mtab" id="mtabCheats" onclick="setModalTab('cheats')">Cheats &amp; Patches</button>
    </div>
    <div class="modal-body" id="paneMeta">
      <div>
        <div class="section-title">Search IGDB</div>
        <div class="search-row">
          <input id="igdbQuery" type="text" placeholder="Game title…" onkeydown="if(event.key==='Enter')searchIgdb()">
          <button class="primary" id="igdbBtn" onclick="searchIgdb()">Search</button>
        </div>
        <label class="note" style="display:flex;align-items:center;gap:6px;margin-bottom:10px">
          <input type="checkbox" id="igdbAll"> Search all platforms (not just Original Xbox)
        </label>
        <div id="igdbStatus" class="note" style="margin-bottom:8px"></div>
        <div id="igdbResults" class="results"></div>
      </div>

      <div>
        <div class="section-title">Metadata &amp; Override</div>
        <div class="cover-row">
          <img id="mCover" alt="">
          <div style="min-width:0;flex:1">
            <div class="sub" id="mFile" style="color:var(--text);font-weight:600"></div>
            <div class="sub" id="mXbe"></div>
            <div class="sub" id="mSources"></div>
            <div style="margin-top:8px">
              <label class="note">Custom cover image (PNG/JPG, max 5 MB):<br>
                <input id="fCover" type="file" accept="image/*" style="margin-top:4px;font-size:12px">
              </label>
            </div>
          </div>
        </div>
        <div class="form-grid">
          <div class="field full"><label>Title</label><input id="fTitle" type="text"></div>
          <div class="field"><label>Region</label><input id="fRegion" type="text" placeholder="North America / Europe / Japan"></div>
          <div class="field"><label>Release Date</label><input id="fDate" type="text" placeholder="YYYY-MM-DD"></div>
          <div class="field"><label>Developer</label><input id="fDev" type="text"></div>
          <div class="field"><label>Publisher</label><input id="fPub" type="text"></div>
          <div class="field"><label>Genre</label><input id="fGenre" type="text"></div>
          <div class="field"><label>Pinned IGDB ID</label><input id="fIgdbId" type="text" placeholder="Optional numeric ID"></div>
          <div class="field full"><label>Summary</label><textarea id="fSummary"></textarea></div>
        </div>
        <div class="actions">
          <button class="primary" id="saveBtn" onclick="saveManual()">Save Override</button>
          <button class="danger" id="resetBtn" onclick="resetOverride()">Reset to Auto</button>
        </div>
        <p class="note" style="margin-top:8px">Overrides are keyed by filename, so multi-disc collections sharing a Title ID can each have their own title and cover.</p>
      </div>
    </div>

    <div class="modal-single" id="paneCheats">
      <div>
        <div class="section-title">Loaded Cheats &amp; Patches</div>
        <div id="cheatList" style="display:flex;flex-direction:column;gap:6px"></div>
      </div>
      <div>
        <div class="section-title">Upload .IPS / .BPS XBE Patch</div>
        <div class="search-row">
          <input id="fPatchFile" type="file" accept=".ips,.bps">
          <button class="primary" onclick="uploadPatch()">Upload Patch</button>
        </div>
        <div id="uploadedPatches" class="note"></div>
      </div>
      <div>
        <div class="section-title">JSON Cheat Pack (<span id="cheatJsonName"></span>)</div>
        <textarea id="fCheatJson" class="code" style="width:100%" placeholder='{"title_id":"53450036","cheats":[{"name":"Widescreen","xbe_patches":[{"find":"39 8E E3 3F","replace":"AB AA AA 3F"}]}]}'></textarea>
        <div class="actions">
          <button class="primary" onclick="saveCheatJson()">Save JSON Cheats</button>
          <button class="danger" onclick="deleteCheatJson()">Delete JSON Pack</button>
        </div>
      </div>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
let GAMES = [];
let IGDB_OK = false;
let FILTER_MODE = 'all';
let CURRENT = null;

function toast(msg, ms=3400){
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(el._t);
  el._t = setTimeout(()=>{ el.style.display = 'none'; }, ms);
}

function fmtBytes(n){
  if(n >= 1073741824) return (n/1073741824).toFixed(2) + ' GB';
  if(n >= 1048576) return (n/1048576).toFixed(1) + ' MB';
  if(n >= 1024) return (n/1024).toFixed(1) + ' KB';
  return n + ' B';
}

function cleanQueryFromFilename(name){
  return name.replace(/\.(iso|xiso|zar|cci)$/i,'')
    .replace(/\s*\([^)]*\)/g,'')
    .replace(/\s*\[[^\]]*\]/g,'')
    .replace(/\s*-\s*/g,' ')
    .trim();
}

function toggleTraces(){
  document.getElementById('traceBox').classList.toggle('open');
}

function setModalTab(which){
  document.getElementById('mtabMeta').classList.toggle('active', which === 'meta');
  document.getElementById('mtabCheats').classList.toggle('active', which === 'cheats');
  document.getElementById('paneMeta').style.display = which === 'meta' ? 'grid' : 'none';
  document.getElementById('paneCheats').style.display = which === 'cheats' ? 'flex' : 'none';
  if(which === 'cheats' && CURRENT) loadCheatsForCurrent();
}

async function pollStatus(){
  try{
    const r = await fetch('/api/status');
    const st = await r.json();
    const badge = document.getElementById('telStatus');
    if(st.playing){
      badge.textContent = `Playing • ${st.peer || 'Xbox'}`;
      badge.className = 'pill live';
    } else if(st.connected){
      badge.textContent = `Menu • ${st.peer || 'Xbox'}`;
      badge.className = 'pill blue';
    } else {
      badge.textContent = st.peer ? `Idle (${st.peer})` : 'Console: Idle';
      badge.className = 'pill';
    }
    document.getElementById('telGame').textContent = st.game ? `${st.game.title} (${st.game.format})` : '—';
    document.getElementById('telReads').textContent = `${st.reads || 0} reads / ${fmtBytes(st.bytes_served || 0)}`;
    document.getElementById('telRate').textContent = `${((st.bps || 0) / 1048576).toFixed(2)} MB/s`;
    const v = st.vnic || {};
    document.getElementById('telVnic').textContent = v.state === 'connected'
      ? `connected (tx ${v.tx || 0} / rx ${v.rx || 0})`
      : (v.state || 'idle');
    document.getElementById('telErr').textContent = `${st.resends || 0} / ${st.errors || 0}`;
    const box = document.getElementById('traceBox');
    box.innerHTML = '';
    for(const tr of (st.traces || []).slice().reverse()){
      const d = document.createElement('div');
      d.className = 'trace-line' + (tr.kind === 'error' ? ' err' : '');
      d.textContent = `[${tr.peer || '-'}] ${tr.text}${tr.value ? ' = ' + tr.value : ''}`;
      box.appendChild(d);
    }
    const cp = document.getElementById('convertPill');
    const cv = st.convert || {};
    if(cv.running){
      cp.style.display = 'inline-block';
      cp.textContent = `ZAR: ${cv.stage} ${cv.file}`;
    } else if(cv.stage && cv.stage !== 'idle'){
      cp.style.display = 'inline-block';
      cp.textContent = cv.error ? `ZAR failed: ${cv.error}` : `ZAR: ${cv.file} → ${cv.stage}`;
    } else {
      cp.style.display = 'none';
    }
  } catch(_){}
}

async function loadGames(){
  const r = await fetch('/api/games');
  const data = await r.json();
  GAMES = data.games || [];
  IGDB_OK = !!data.igdb_configured;
  document.getElementById('countPill').textContent = `${GAMES.length} games`;
  const sp = document.getElementById('statePill');
  if(data.overrides_error){
    sp.textContent = data.overrides_error;
    sp.className = 'pill warn';
  } else if(data.playing){
    sp.textContent = 'Game active (reloads queued)';
    sp.className = 'pill warn';
  } else {
    sp.textContent = IGDB_OK ? 'Ready • IGDB connected' : 'Ready • IGDB not configured';
    sp.className = 'pill live';
  }
  buildCards();
  renderGrid();
}

function duplicateTitleIds(){
  const counts = {};
  for(const g of GAMES){ counts[g.title_id] = (counts[g.title_id]||0) + 1; }
  return new Set(Object.keys(counts).filter(k => counts[k] > 1));
}

function renderGrid(){
  const q = document.getElementById('filterInput').value.trim().toLowerCase();
  const dupes = duplicateTitleIds();
  const shown = new Set(GAMES.filter(g => {
    if(FILTER_MODE === 'no-igdb' && g.sources.includes('igdb')) return false;
    if(FILTER_MODE === 'no-cover' && g.has_cover) return false;
    if(FILTER_MODE === 'cheats' && !(g.cheat_count > 0)) return false;
    if(FILTER_MODE === 'multidisc' && !(g.disc_total > 1)) return false;
    if(FILTER_MODE === 'dupes' && !dupes.has(g.title_id)) return false;
    if(FILTER_MODE === 'overridden' && !g.sources.includes('override')) return false;
    if(!q) return true;
    return (g.title||'').toLowerCase().includes(q)
      || (g.file||'').toLowerCase().includes(q)
      || (g.serial||'').toLowerCase().includes(q)
      || (g.title_id||'').toLowerCase().includes(q)
      || (g.format||'').toLowerCase().includes(q);
  }));
  for(const g of GAMES) g.card.toggleAttribute('hidden', !shown.has(g));
}

function buildCards(){
  const dupes = duplicateTitleIds();
  const grid = document.getElementById('grid');
  grid.innerHTML = '';
  for(const g of GAMES){
    const card = g.card = document.createElement('div');
    card.className = 'card';
    card.onclick = () => openModal(g);
    let thumb;
    if(g.has_cover){
      thumb = document.createElement('img');
      thumb.className = 'thumb';
      thumb.loading = 'lazy';
      thumb.src = `/api/cover/${g.volume}?v=${g.cover_version}`;
      thumb.alt = '';
    } else {
      thumb = document.createElement('div');
      thumb.className = 'thumb';
      thumb.textContent = 'No Cover';
    }
    const meta = document.createElement('div');
    meta.className = 'meta';
    const t = document.createElement('div');
    t.className = 'title';
    t.textContent = g.title || g.xbe_title || g.file;
    const s1 = document.createElement('div');
    s1.className = 'sub';
    s1.textContent = `${g.serial} • ${g.region || 'Unknown region'}${g.release_date ? ' • ' + g.release_date : ''}`;
    const s2 = document.createElement('div');
    s2.className = 'sub';
    s2.textContent = g.file;
    const badges = document.createElement('div');
    badges.className = 'badges';
    const bf = document.createElement('span');
    bf.className = 'badge fmt';
    bf.textContent = g.format || 'ISO';
    badges.appendChild(bf);
    if(g.disc_total > 1){
      const bd = document.createElement('span');
      bd.className = 'badge ov';
      bd.textContent = `disc ${g.disc_num}/${g.disc_total}`;
      badges.appendChild(bd);
    }
    if(g.cheat_count > 0){
      const bc = document.createElement('span');
      bc.className = 'badge ov';
      bc.textContent = `${g.cheat_count} cheats`;
      badges.appendChild(bc);
    }
    for(const src of g.sources){
      const b = document.createElement('span');
      b.className = 'badge' + (src === 'override' ? ' ov' : '');
      b.textContent = src;
      badges.appendChild(b);
    }
    if(!g.sources.includes('igdb')){
      const b = document.createElement('span');
      b.className = 'badge miss';
      b.textContent = 'no igdb';
      badges.appendChild(b);
    }
    if(dupes.has(g.title_id)){
      const b = document.createElement('span');
      b.className = 'badge miss';
      b.textContent = 'shared id';
      badges.appendChild(b);
    }
    meta.append(t, s1, s2, badges);
    card.append(thumb, meta);
    grid.appendChild(card);
  }
}

function openModal(g){
  CURRENT = g;
  setModalTab('meta');
  document.getElementById('mTitle').textContent = g.title || g.file;
  document.getElementById('mSerial').textContent = `${g.serial} (vol ${g.volume})`;
  document.getElementById('mFormat').textContent = `${g.format || 'ISO'} • ${fmtBytes(g.size || 0)}`;
  document.getElementById('convertBtn').style.display = g.convertible ? 'inline-block' : 'none';
  document.getElementById('mFile').textContent = g.file;
  document.getElementById('mXbe').textContent = `XBE: ${g.xbe_title} • ID ${g.title_id}`;
  document.getElementById('mSources').textContent = `Sources: ${g.sources.join(', ') || 'none'}`;
  const img = document.getElementById('mCover');
  img.src = g.has_cover ? `/api/cover/${g.volume}?v=${g.cover_version}` : '';
  img.style.visibility = g.has_cover ? 'visible' : 'hidden';

  const ov = g.override || {};
  document.getElementById('fTitle').value = ov.title || g.title || '';
  document.getElementById('fRegion').value = ov.region || g.region || '';
  document.getElementById('fDate').value = ov.release_date || g.release_date || '';
  document.getElementById('fDev').value = ov.developer || g.developer || '';
  document.getElementById('fPub').value = ov.publisher || g.publisher || '';
  document.getElementById('fGenre').value = ov.genre || g.genre || '';
  document.getElementById('fSummary').value = ov.summary || g.summary || '';
  document.getElementById('fIgdbId').value = ov.igdb_id || '';
  document.getElementById('fCover').value = '';
  document.getElementById('resetBtn').style.display = Object.keys(ov).length ? 'inline-block' : 'none';

  const suggested = cleanQueryFromFilename(g.file) || g.title || g.xbe_title;
  document.getElementById('igdbQuery').value = suggested;
  document.getElementById('igdbAll').checked = false;
  document.getElementById('igdbResults').innerHTML = '';
  document.getElementById('igdbStatus').textContent = IGDB_OK
    ? 'Click Search to look up candidate matches on IGDB.'
    : 'IGDB credentials are not configured; you can still edit fields or upload a cover manually.';
  document.getElementById('igdbBtn').disabled = !IGDB_OK;
  document.getElementById('modalBg').classList.add('open');
}

function closeModal(){
  document.getElementById('modalBg').classList.remove('open');
  CURRENT = null;
}

async function loadCheatsForCurrent(){
  if(!CURRENT) return;
  document.getElementById('cheatJsonName').textContent = `${CURRENT.title_id}.json`;
  const r = await fetch(`/api/cheats/${CURRENT.title_id}`);
  const data = await r.json();
  const list = document.getElementById('cheatList');
  list.innerHTML = '';
  if(!(data.cheats || []).length){
    list.innerHTML = '<div class="note">No cheats or patches loaded for this Title ID yet.</div>';
  } else {
    for(const c of data.cheats){
      const row = document.createElement('div');
      row.className = 'cheat-item';
      row.innerHTML = `<strong style="flex:1"></strong><span class="badge ov"></span>`;
      row.querySelector('strong').textContent = c.name + (c.description ? ` — ${c.description}` : '');
      row.querySelector('span').textContent = c.kind;
      list.appendChild(row);
    }
  }
  document.getElementById('fCheatJson').value = data.json_text || '';
  const up = document.getElementById('uploadedPatches');
  up.innerHTML = '';
  for(const fn of (data.patch_files || [])){
    const span = document.createElement('span');
    span.style.marginRight = '10px';
    span.textContent = fn + ' ';
    const del = document.createElement('button');
    del.className = 'danger';
    del.style.padding = '2px 7px';
    del.textContent = '×';
    del.onclick = () => deletePatchFile(fn);
    span.appendChild(del);
    up.appendChild(span);
  }
}

async function saveCheatJson(){
  if(!CURRENT) return;
  try{
    const r = await fetch(`/api/cheats/${CURRENT.title_id}`, {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({json: document.getElementById('fCheatJson').value}),
    });
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Save failed');
    await loadGames();
    await loadCheatsForCurrent();
    toast('Cheat JSON saved and library refreshed!');
  } catch(e){ toast('Error: ' + e.message, 5000); }
}

async function deleteCheatJson(){
  if(!CURRENT) return;
  try{
    const r = await fetch(`/api/cheats/${CURRENT.title_id}`, {method:'DELETE'});
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Delete failed');
    await loadGames();
    await loadCheatsForCurrent();
    toast('Cheat JSON deleted');
  } catch(e){ toast('Error: ' + e.message, 5000); }
}

async function uploadPatch(){
  if(!CURRENT) return;
  const inp = document.getElementById('fPatchFile');
  if(!inp.files || !inp.files[0]) return toast('Choose an .ips or .bps file first');
  try{
    const b64 = await fileToBase64(inp.files[0]);
    const r = await fetch(`/api/cheats/${CURRENT.title_id}`, {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({patch_name: inp.files[0].name, patch_base64: b64}),
    });
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Upload failed');
    inp.value = '';
    await loadGames();
    await loadCheatsForCurrent();
    toast('Patch uploaded and library refreshed!');
  } catch(e){ toast('Error: ' + e.message, 5000); }
}

async function deletePatchFile(fname){
  if(!CURRENT) return;
  try{
    const r = await fetch(`/api/cheats/${CURRENT.title_id}?file=${encodeURIComponent(fname)}`, {method:'DELETE'});
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Delete failed');
    await loadGames();
    await loadCheatsForCurrent();
    toast(`Deleted ${fname}`);
  } catch(e){ toast('Error: ' + e.message, 5000); }
}

async function startConvert(){
  if(!CURRENT) return;
  try{
    const r = await fetch('/api/convert', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({volume: CURRENT.volume}),
    });
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Conversion failed');
    toast(`Started ISO → ZAR conversion to ${data.output}`);
    pollStatus();
  } catch(e){ toast('Error: ' + e.message, 5000); }
}

async function searchIgdb(){
  const q = document.getElementById('igdbQuery').value.trim();
  if(!q) return;
  const all = document.getElementById('igdbAll').checked ? '1' : '0';
  const btn = document.getElementById('igdbBtn');
  const st = document.getElementById('igdbStatus');
  const box = document.getElementById('igdbResults');
  btn.disabled = true;
  st.textContent = 'Searching IGDB…';
  box.innerHTML = '';
  try{
    const r = await fetch(`/api/igdb/search?q=${encodeURIComponent(q)}&all_platforms=${all}`);
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Search failed');
    const items = data.results || [];
    st.textContent = items.length ? `${items.length} matches found:` : 'No matches found. Try shortening the query or checking "Search all platforms".';
    for(const item of items){
      const row = document.createElement('div');
      row.className = 'res';
      const img = document.createElement('img');
      if(item.cover_url) img.src = item.cover_url;
      img.alt = '';
      const info = document.createElement('div');
      info.className = 'res-info';
      const name = document.createElement('div');
      name.className = 'res-name';
      name.textContent = `${item.name} (#${item.id})`;
      const sub = document.createElement('div');
      sub.className = 'res-sub';
      sub.textContent = [item.release_date, item.developer, item.genre].filter(Boolean).join(' • ');
      const sum = document.createElement('div');
      sum.className = 'res-sum';
      sum.textContent = item.summary || '';
      const act = document.createElement('div');
      act.style.marginTop = '6px';
      const use = document.createElement('button');
      use.className = 'primary';
      use.textContent = 'Use this match';
      use.onclick = () => applyIgdbMatch(item.id);
      act.appendChild(use);
      info.append(name, sub, sum, act);
      row.append(img, info);
      box.appendChild(row);
    }
  } catch(e){
    st.textContent = 'Error: ' + e.message;
  } finally {
    btn.disabled = !IGDB_OK;
  }
}

async function applyIgdbMatch(igdbId){
  if(!CURRENT) return;
  try{
    const r = await fetch(`/api/games/${CURRENT.volume}/override`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({igdb_id: igdbId}),
    });
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Failed to apply match');
    await loadGames();
    const updated = GAMES.find(x => x.volume === CURRENT.volume);
    if(updated) openModal(updated);
    toast(data.deferred ? 'Match saved (Xbox will update when back in menu)' : 'IGDB match applied and catalog refreshed!');
  } catch(e){
    toast('Error: ' + e.message, 5000);
  }
}

function fileToBase64(file){
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || '');
      const idx = res.indexOf(',');
      resolve(idx >= 0 ? res.slice(idx + 1) : res);
    };
    reader.onerror = () => reject(new Error('Could not read file'));
    reader.readAsDataURL(file);
  });
}

async function saveManual(){
  if(!CURRENT) return;
  const btn = document.getElementById('saveBtn');
  btn.disabled = true;
  try{
    const payload = {};
    const fields = [
      ['title','fTitle'], ['region','fRegion'], ['release_date','fDate'],
      ['developer','fDev'], ['publisher','fPub'], ['genre','fGenre'], ['summary','fSummary']
    ];
    for(const [k, id] of fields){
      const val = document.getElementById(id).value.trim();
      if(val && val !== (CURRENT[k] || '')) payload[k] = val;
      else if(CURRENT.override && CURRENT.override[k] && val) payload[k] = val;
    }
    const igdbVal = document.getElementById('fIgdbId').value.trim();
    if(igdbVal) payload.igdb_id = parseInt(igdbVal, 10);
    if(CURRENT.override && CURRENT.override.cover_file) payload.cover_file = CURRENT.override.cover_file;
    const fileInput = document.getElementById('fCover');
    if(fileInput.files && fileInput.files[0]){
      if(fileInput.files[0].size > 5 * 1024 * 1024) throw new Error('Cover image exceeds 5 MB limit');
      payload.cover_base64 = await fileToBase64(fileInput.files[0]);
    }
    const r = await fetch(`/api/games/${CURRENT.volume}/override`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Save failed');
    await loadGames();
    const updated = GAMES.find(x => x.volume === CURRENT.volume);
    if(updated) openModal(updated);
    toast(data.deferred ? 'Override saved (Xbox will update when back in menu)' : 'Override saved and catalog refreshed!');
  } catch(e){
    toast('Error: ' + e.message, 5000);
  } finally {
    btn.disabled = false;
  }
}

async function resetOverride(){
  if(!CURRENT) return;
  try{
    const r = await fetch(`/api/games/${CURRENT.volume}/override`, {method: 'DELETE'});
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Reset failed');
    await loadGames();
    const updated = GAMES.find(x => x.volume === CURRENT.volume);
    if(updated) openModal(updated);
    toast(data.deferred ? 'Reset saved (Xbox will update when back in menu)' : 'Override cleared and catalog refreshed!');
  } catch(e){
    toast('Error: ' + e.message, 5000);
  }
}

async function rescanLibrary(){
  const btn = document.getElementById('rescanBtn');
  btn.disabled = true;
  try{
    const r = await fetch('/api/rescan', {method: 'POST'});
    const data = await r.json();
    if(!r.ok) throw new Error(data.error || 'Rescan failed');
    await loadGames();
    toast(data.deferred ? 'Game is active — rescan deferred' : `Library rescanned (${data.games} games)`);
  } catch(e){
    toast('Error: ' + e.message, 5000);
  } finally {
    btn.disabled = false;
  }
}

document.getElementById('filterInput').addEventListener('input', renderGrid);
for(const tab of document.querySelectorAll('.tab')){
  tab.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    tab.classList.add('active');
    FILTER_MODE = tab.dataset.mode;
    renderGrid();
  });
}
loadGames();
pollStatus();
setInterval(pollStatus, 2000);
</script>
</body>
</html>
"""


def _serialize_cheat(entry):
    has_xbe = bool(getattr(entry, "xbe_patches", None))
    has_mem = bool(getattr(entry, "memory_ops", None))
    kind = "XBE+MEM" if (has_xbe and has_mem) else ("XBE" if has_xbe else ("MEM" if has_mem else "EMPTY"))
    return {
        "name": entry.name,
        "description": entry.description,
        "kind": kind,
        "mem_ops": len(getattr(entry, "memory_ops", ()) or ()),
        "xbe_patches": len(getattr(entry, "xbe_patches", ()) or ()),
    }


def make_handler(get_games, metadata, reload_library, activity, log=None, telemetry=None, get_cheats=None,
                 cheat_write_dir=None, zar_out_dir=None):
    converter = _ConvertManager(zar_out_dir=zar_out_dir, reload_library=reload_library, log=log)
    cheat_dir = Path(cheat_write_dir) if cheat_write_dir else (
        metadata.cache / "cheats" if getattr(metadata, "cache", None) else None
    )

    class WebHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, status, content_type, body, cache="no-store"):
            text = not content_type.startswith("image/")
            packed = text and len(body) > 1024 and accepts_gzip(self.headers.get("Accept-Encoding", ""))
            if packed:
                body = gzip.compress(body, 1)
            self.send_response(status)
            if text:
                self.send_header("Vary", "Accept-Encoding")
            if packed:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status, payload):
            self._send(status, "application/json; charset=utf-8", json.dumps(payload).encode("utf-8"))

        def _read_json(self):
            raw_len = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_len)
            except ValueError:
                return None, (HTTPStatus.BAD_REQUEST, "invalid Content-Length")
            if length < 0 or length > MAX_BODY_BYTES:
                return None, (HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large")
            body = self.rfile.read(length) if length else b"{}"
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None, (HTTPStatus.BAD_REQUEST, "invalid JSON")
            if not isinstance(parsed, dict):
                return None, (HTTPStatus.BAD_REQUEST, "JSON body must be an object")
            return parsed, None

        def _find_game(self, vol_str):
            try:
                volume = int(vol_str)
            except ValueError:
                return None
            for game in get_games():
                if game.volume == volume:
                    return game
            return None

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path == "/" or path == "/index.html":
                self._send(HTTPStatus.OK, "text/html; charset=utf-8", HTML_PAGE.encode("utf-8"))
                return
            if path == "/api/status":
                games_by_vol = {g.volume: g for g in get_games()}
                if telemetry is not None:
                    snap = telemetry.snapshot(games_by_vol)
                else:
                    snap = {
                        "connected": False,
                        "playing": bool(activity and activity.get("playing")),
                        "peer": "",
                        "idle_sec": None,
                        "volume": None,
                        "game": None,
                        "reads": 0,
                        "bytes_served": 0,
                        "resends": 0,
                        "errors": 0,
                        "bps": 0,
                        "vnic": {"state": "idle", "traps": 0, "tx": 0, "rx": 0},
                        "traces": [],
                    }
                snap["convert"] = converter.snapshot()
                self._json(HTTPStatus.OK, snap)
                return
            if path == "/api/convert/status":
                self._json(HTTPStatus.OK, converter.snapshot())
                return
            if path == "/api/games":
                by_title = get_cheats() if get_cheats else {}
                games = [game_to_dict(g, metadata, by_title) for g in get_games()]
                self._json(HTTPStatus.OK, {
                    "games": games,
                    "playing": bool(activity and activity.get("playing")),
                    "igdb_configured": bool(metadata and metadata.igdb_credentials and not metadata.offline),
                    "overrides_error": metadata.overrides_error() if hasattr(metadata, "overrides_error") else "",
                })
                return
            if path.startswith("/api/cheats/"):
                tid_str = path[len("/api/cheats/"):].upper()
                if not TITLE_ID_RE.match(tid_str):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "title_id must be 8 hex digits"})
                    return
                tid = int(tid_str, 16)
                by_title = get_cheats() if get_cheats else {}
                entries = [_serialize_cheat(e) for e in by_title.get(tid, [])]
                json_text = ""
                patch_files = []
                if cheat_dir is not None:
                    jf = cheat_dir / f"{tid_str}.json"
                    if jf.is_file():
                        json_text = jf.read_text(encoding="utf-8", errors="replace")
                    sub = cheat_dir / tid_str
                    if sub.is_dir():
                        patch_files = sorted(p.name for p in sub.iterdir()
                                             if p.is_file() and p.suffix.lower() in (".ips", ".bps"))
                self._json(HTTPStatus.OK, {
                    "title_id": tid_str,
                    "cheats": entries,
                    "json_text": json_text,
                    "patch_files": patch_files,
                })
                return
            if path.startswith("/api/cover/"):
                game = self._find_game(path[len("/api/cover/"):])
                if game is None or not game.cover:
                    self._send(HTTPStatus.NOT_FOUND, "text/plain", b"no cover")
                    return
                kind, body, version = web_cover(game)
                if not body:
                    self._send(HTTPStatus.NOT_FOUND, "text/plain", b"invalid cover")
                    return
                current = parsed.query == f"v={version}"
                self._send(HTTPStatus.OK, kind, body, "public, max-age=31536000, immutable" if current else "no-store")
                return
            if path == "/api/igdb/search":
                if not metadata or not metadata.igdb_credentials or metadata.offline:
                    self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "IGDB credentials not configured"})
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                term = (qs.get("q") or [""])[0].strip()
                all_platforms = (qs.get("all_platforms") or ["0"])[0] in ("1", "true", "yes")
                if not term:
                    self._json(HTTPStatus.OK, {"results": []})
                    return
                try:
                    results = metadata.igdb_search(term, limit=15, all_platforms=all_platforms)
                except (OSError, ValueError, KeyError, urllib.error.HTTPError) as err:
                    self._json(HTTPStatus.BAD_GATEWAY, {"error": str(err)})
                    return
                self._json(HTTPStatus.OK, {"results": results})
                return
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path == "/api/rescan":
                games = reload_library()
                if games is None:
                    self._json(HTTPStatus.OK, {"deferred": True, "games": len(get_games())})
                else:
                    self._json(HTTPStatus.OK, {"deferred": False, "games": len(games)})
                return
            if path == "/api/convert":
                body, err = self._read_json()
                if err is not None:
                    self._json(err[0], {"error": err[1]})
                    return
                game = self._find_game(str(body.get("volume", "")))
                if game is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "unknown volume"})
                    return
                try:
                    st = converter.start(game)
                except RuntimeError as exc:
                    self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
                    return
                except (ValueError, OSError) as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._json(HTTPStatus.ACCEPTED, st)
                return
            if path.startswith("/api/cheats/"):
                if cheat_dir is None:
                    self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "writable cheats directory not configured"})
                    return
                tid_str = path[len("/api/cheats/"):].upper()
                if not TITLE_ID_RE.match(tid_str):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "title_id must be 8 hex digits"})
                    return
                body, err = self._read_json()
                if err is not None:
                    self._json(err[0], {"error": err[1]})
                    return
                cheat_dir.mkdir(parents=True, exist_ok=True)
                if "json" in body:
                    raw_text = str(body["json"]).strip()
                    if not raw_text:
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON content is empty"})
                        return
                    try:
                        parsed_pack = json.loads(raw_text)
                        if not isinstance(parsed_pack, dict):
                            raise ValueError("cheat pack must be a JSON object")
                        parsed_pack.setdefault("title_id", tid_str)
                        tmp = cheat_dir / f"{tid_str}.json.tmp"
                        tmp.write_text(json.dumps(parsed_pack, indent=2), encoding="utf-8")
                        cheats_mod._parse_json_file(tmp)
                        tmp.replace(cheat_dir / f"{tid_str}.json")
                    except (ValueError, OSError) as exc:
                        tmp = cheat_dir / f"{tid_str}.json.tmp"
                        if tmp.exists():
                            tmp.unlink()
                        self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                        return
                elif "patch_name" in body and "patch_base64" in body:
                    fname = Path(str(body["patch_name"])).name
                    if not SAFE_PATCH_RE.match(fname):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "patch filename must end in .ips or .bps"})
                        return
                    try:
                        raw = base64.b64decode(str(body["patch_base64"]), validate=True)
                        if len(raw) > 4 * 1024 * 1024:
                            raise ValueError("patch exceeds 4 MiB limit")
                        sub = cheat_dir / tid_str
                        sub.mkdir(parents=True, exist_ok=True)
                        (sub / fname).write_bytes(raw)
                    except (ValueError, OSError) as exc:
                        self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                        return
                else:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "provide 'json' or 'patch_name'+'patch_base64'"})
                    return
                games = reload_library()
                self._json(HTTPStatus.OK, {"saved": True, "deferred": games is None})
                return
            if path.startswith("/api/games/") and path.endswith("/override"):
                vol_str = path[len("/api/games/"):-len("/override")]
                game = self._find_game(vol_str)
                if game is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "unknown volume"})
                    return
                body, err = self._read_json()
                if err is not None:
                    self._json(err[0], {"error": err[1]})
                    return
                key = game.path.name
                entry = {}
                if "igdb_id" in body and body["igdb_id"] not in (None, "", 0):
                    try:
                        entry["igdb_id"] = int(body["igdb_id"])
                    except (TypeError, ValueError):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "igdb_id must be an integer"})
                        return
                for field_name in library.OVERRIDE_TEXT_FIELDS:
                    if field_name in body and isinstance(body[field_name], str) and body[field_name].strip():
                        entry[field_name] = body[field_name].strip()
                if isinstance(body.get("cover_file"), str) and body["cover_file"].strip():
                    entry["cover_file"] = body["cover_file"].strip()
                if isinstance(body.get("cover_base64"), str) and body["cover_base64"].strip():
                    ov_err = metadata.overrides_error() if hasattr(metadata, "overrides_error") else ""
                    if ov_err:
                        self._json(HTTPStatus.BAD_REQUEST, {"error": ov_err})
                        return
                    try:
                        raw = base64.b64decode(body["cover_base64"], validate=True)
                        entry["cover_file"] = metadata.save_custom_cover(key, raw)
                    except (ValueError, OSError) as exc:
                        self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                        return
                try:
                    saved = metadata.save_override(key, entry)
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                if log:
                    log({"event": "override-saved", "file": key, "override": saved})
                games = reload_library()
                self._json(HTTPStatus.OK, {
                    "override": saved,
                    "deferred": games is None,
                    "games": len(games) if games is not None else len(get_games()),
                })
                return
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_DELETE(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path.startswith("/api/cheats/"):
                if cheat_dir is None:
                    self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "writable cheats directory not configured"})
                    return
                tid_str = path[len("/api/cheats/"):].upper()
                if not TITLE_ID_RE.match(tid_str):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "title_id must be 8 hex digits"})
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                fname = (qs.get("file") or [""])[0].strip()
                if fname:
                    if not SAFE_PATCH_RE.match(fname):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid patch filename"})
                        return
                    target = cheat_dir / tid_str / fname
                else:
                    target = cheat_dir / f"{tid_str}.json"
                if target.is_file():
                    target.unlink()
                games = reload_library()
                self._json(HTTPStatus.OK, {"deleted": True, "deferred": games is None})
                return
            if path.startswith("/api/games/") and path.endswith("/override"):
                vol_str = path[len("/api/games/"):-len("/override")]
                game = self._find_game(vol_str)
                if game is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "unknown volume"})
                    return
                try:
                    metadata.delete_override(game.path.name)
                    metadata.delete_override(game.serial)
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                if log:
                    log({"event": "override-deleted", "file": game.path.name})
                games = reload_library()
                self._json(HTTPStatus.OK, {
                    "deferred": games is None,
                    "games": len(games) if games is not None else len(get_games()),
                })
                return
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    return WebHandler


def start_web_server(bind, port, get_games, metadata, reload_library, activity=None, log=None, telemetry=None,
                     get_cheats=None, cheat_write_dir=None, zar_out_dir=None):
    handler = make_handler(get_games, metadata, reload_library, activity, log, telemetry=telemetry,
                           get_cheats=get_cheats, cheat_write_dir=cheat_write_dir, zar_out_dir=zar_out_dir)
    server = ThreadingHTTPServer((bind, port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
