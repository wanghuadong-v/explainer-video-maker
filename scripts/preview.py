# -*- coding: utf-8 -*-
"""生成带音轨的浏览器预览页 preview.html，用于渲染前的人工确认。

用法：
    py preview.py --project <工程目录>
    py preview.py --project <工程目录> --draft      # 配音前的画面草稿预览
    py preview.py --project <工程目录> --draft --name draft.html

读取 index.html（无声、可 __seek），注入播放条与音轨，输出 preview.html。
画面与成片共用同一套 render(t)，不会因为预览多写一份动画。

快捷键：空格 播放/暂停，←/→ 跳 2 秒，,/. 逐帧（1/30 秒）。

--draft（配音前）：
    只用估算时间轴跑内部时钟，不加载音轨，输出 draft.html。
    用途是让用户在配音前先把画面、场景切换、字幕断句看一遍，
    省掉「配完音才发现画面要重做」的返工。
    草稿模式下的字幕时刻是估算值，音画同步必须在 build_voice.py 之后复核。
"""
import argparse
import json
import sys
from pathlib import Path

EXTRA_HEAD = """
<style>
  /* 预览页专用：铺满窗口并等比缩放，不改动 #stage 内部任何样式 */
  html, body { width: 100%; height: 100%; overflow: hidden; background: #05070b; }
  #stage { position: absolute; top: 0; left: 0; transform-origin: 0 0; }
  #pvbar { position: fixed; left: 0; right: 0; bottom: 0; height: 58px; z-index: 999;
    display: flex; align-items: center; gap: 16px; padding: 0 20px;
    background: #0b1018; border-top: 1px solid #1b2432;
    font: 15px/1 Consolas, "Microsoft YaHei", monospace; color: #8b98a8; }
  #pv-play { width: 38px; height: 38px; border-radius: 50%; border: 1px solid #2c3a4e;
    background: #131c29; color: #7ee787; font-size: 15px; cursor: pointer;
    display: flex; align-items: center; justify-content: center; flex: none; }
  #pv-play:hover { border-color: #3d5a86; background: #172335; }
  #pv-time { flex: none; color: #aeb9c7; font-variant-numeric: tabular-nums; white-space: nowrap; }
  #pv-track { position: relative; flex: 1; height: 24px; cursor: pointer; }
  #pv-track::before { content: ""; position: absolute; left: 0; right: 0; top: 9px; height: 6px;
    border-radius: 3px; background: #1b2432; }
  #pv-fill { position: absolute; left: 0; top: 9px; height: 6px; width: 0; border-radius: 3px;
    background: linear-gradient(90deg, #7ee787, #58a6ff); }
  #pv-knob { position: absolute; top: 6px; left: 0; width: 12px; height: 12px; margin-left: -6px;
    border-radius: 50%; background: #cfe3ff; box-shadow: 0 0 10px rgba(88,166,255,.55); }
  .pv-hint { flex: none; color: #56657a; font-size: 13px; }
  .pv-tag { flex: none; padding: 4px 9px; border: 1px solid #33405a; border-radius: 999px;
    color: #8fb6e8; font-size: 12px; letter-spacing: 1px; }
  .pv-tag.pv-draft { border-color: #6b4a1e; color: #e8b06a; }
</style>
"""

EXTRA_BODY = """
<audio id="pv-audio" src="voice/track.wav" preload="auto"></audio>
<div id="pvbar">
  <button id="pv-play" type="button" title="播放 / 暂停">&#9654;</button>
  <span id="pv-time">00:00.00 / 00:00.00</span>
  <div id="pv-track"><div id="pv-fill"></div><i id="pv-knob"></i></div>
  <span class="pv-hint">空格 播放/暂停 · ←/→ 2 秒 · , . 逐帧</span>
  <span class="pv-tag">预览版</span>
</div>
<script>
(function(){
  "use strict";
  var stage = document.getElementById('stage');
  var audio = document.getElementById('pv-audio');
  var DRAFT = window.__pvDraft === true;
  var btn = document.getElementById('pv-play');
  var fill = document.getElementById('pv-fill');
  var knob = document.getElementById('pv-knob');
  var timeEl = document.getElementById('pv-time');
  var TOTAL = (window.__meta && window.__meta.total) || 0;
  var playing = false, raf = 0, last = 0, clockT = 0, useClock = DRAFT;
  if (DRAFT && audio) { audio.removeAttribute('src'); audio.load && audio.load(); }

  function ts(v){
    v = Math.max(0, v || 0);
    var m = Math.floor(v / 60), s = v - m * 60;
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s.toFixed(2);
  }
  function now(){ return useClock ? clockT : audio.currentTime; }
  function draw(){
    var t = now();
    if (typeof window.__seek === 'function') window.__seek(Math.min(t, TOTAL));
    var p = TOTAL ? Math.min(100, t / TOTAL * 100) : 0;
    fill.style.width = p + '%';
    knob.style.left = p + '%';
    timeEl.textContent = ts(t) + ' / ' + ts(TOTAL);
  }
  function tick(tsNow){
    if (!playing) return;
    var dt = (tsNow - last) / 1000;
    last = tsNow;
    if (useClock){
      clockT += dt;
      if (TOTAL && clockT >= TOTAL){ clockT = TOTAL; stop(); draw(); return; }
    }
    draw();
    raf = requestAnimationFrame(tick);
  }
  function start(){
    if (playing) return;
    if (TOTAL && now() >= TOTAL - 0.05){
      if (useClock) clockT = 0; else audio.currentTime = 0;
    }
    playing = true;
    last = performance.now();
    btn.innerHTML = '&#10074;&#10074;';
    if (!useClock){
      audio.play().catch(function(){
        useClock = true;
        clockT = audio.currentTime || 0;
      });
    }
    raf = requestAnimationFrame(tick);
  }
  function stop(){
    playing = false;
    cancelAnimationFrame(raf);
    if (!useClock) audio.pause();
    btn.innerHTML = '&#9654;';
  }
  function toggle(){ if (playing) stop(); else start(); }
  function seekTo(t){
    t = Math.max(0, Math.min(TOTAL || t, t));
    if (useClock) clockT = t; else audio.currentTime = t;
    draw();
  }

  if (audio) {
    audio.addEventListener('error', function(){ useClock = true; });
    audio.addEventListener('ended', function(){ stop(); seekTo(TOTAL); });
  }
  btn.addEventListener('click', toggle);
  document.getElementById('pv-track').addEventListener('click', function(e){
    var r = this.getBoundingClientRect();
    var f = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
    seekTo(f * (TOTAL || 0));
  });
  window.addEventListener('keydown', function(e){
    if (e.code === 'Space'){ e.preventDefault(); toggle(); }
    else if (e.code === 'ArrowRight'){ e.preventDefault(); seekTo(now() + 2); }
    else if (e.code === 'ArrowLeft'){ e.preventDefault(); seekTo(now() - 2); }
    else if (e.key === ',' || e.key === '.'){
      e.preventDefault();
      if (playing) stop();
      seekTo(now() + (e.key === '.' ? 1 / 30 : -1 / 30));
    }
  });

  function fit(){
    var barH = 58;
    var s = Math.min(window.innerWidth / 1920, (window.innerHeight - barH) / 1080);
    stage.style.transform = 'scale(' + s + ')';
    stage.style.left = Math.max(0, (window.innerWidth - 1920 * s) / 2) + 'px';
    stage.style.top = Math.max(0, (window.innerHeight - barH - 1080 * s) / 2) + 'px';
  }
  window.addEventListener('resize', fit);
  fit();
  draw();
  window.__pv = { play: start, pause: stop, seek: seekTo, total: TOTAL };
})();
</script>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=".")
    ap.add_argument("--name", default=None, help="输出文件名，默认 preview.html / 草稿模式 draft.html")
    ap.add_argument("--draft", action="store_true",
                    help="配音前的画面草稿预览：不加载音轨，走估算时间轴")
    a = ap.parse_args()
    if a.name is None:
        a.name = "draft.html" if a.draft else "preview.html"

    project = Path(a.project).resolve()
    html_path = project / "index.html"
    tpl_path = project / "index.template.html"
    tl_path = project / "timeline.json"

    tl = None
    if tl_path.exists():
        tl = json.loads(tl_path.read_text(encoding="utf-8"))
    estimated = bool(tl and tl.get("estimated"))

    # 有模板就以模板为准，顺带刷新 index.html，保证预览、渲染用的是同一份 HTML
    if tpl_path.exists():
        html = tpl_path.read_text(encoding="utf-8")
        if "/*__TIMELINE__*/null" in html:
            if not tl:
                raise SystemExit(
                    "模板需要 timeline.json。配音前先跑 scripts/draft_timeline.py 生成草稿时间轴；"
                    "已经确认过画面就跑 scripts/build_voice.py。")
            payload = json.dumps(tl, ensure_ascii=False, separators=(",", ":"))
            html = html.replace("/*__TIMELINE__*/null", payload)
        html_path.write_text(html, encoding="utf-8")
        print("index.html 已按模板刷新")
    elif html_path.exists():
        html = html_path.read_text(encoding="utf-8")
    else:
        raise SystemExit("缺少 index.template.html 和 index.html，先建工程并写动画")

    # 讲稿改过但没重新配音时，字幕还是旧的，提前提醒
    script_path = project / "script.json"
    if tl and script_path.exists():
        try:
            script = json.loads(script_path.read_text(encoding="utf-8"))
            old = [s["text"] for s in tl["segments"]]
            new = [s.get("text", "") for s in script]
            if old != new:
                hint = "draft_timeline.py" if estimated else "build_voice.py"
                print(f"WARN script.json 与 timeline.json 不一致，先重跑 {hint}")
        except Exception:
            pass

    if "window.__seek" not in html:
        raise SystemExit("HTML 里没有 window.__seek，动画脚本可能提前抛错，先修页面")
    if "id=\"pvbar\"" in html:
        raise SystemExit("HTML 里已经注入过播放条，请从模板重新生成")

    total = tl.get("total") if tl else None

    body = EXTRA_BODY
    if a.draft:
        # 草稿模式：去掉音轨元素，打上草稿标记，播放条走内部时钟
        body = body.replace(
            '<audio id="pv-audio" src="voice/track.wav" preload="auto"></audio>', "")
        body = body.replace('<span class="pv-tag">预览版</span>',
                            '<span class="pv-tag pv-draft">画面草稿 · 未配音</span>')
        body = body.replace('"use strict";', '"use strict";\n  window.__pvDraft = true;', 1)

    html = html.replace("</head>", EXTRA_HEAD + "</head>", 1)
    if "</body>" in html:
        html = html.replace("</body>", body + "</body>", 1)
    else:
        html += body

    out = project / a.name
    out.write_text(html, encoding="utf-8")

    print(("draft  : " if a.draft else "preview: ") + str(out))
    if total:
        kind = "草稿估算" if estimated else "实测"
        print(f"total  : {total:.2f}s ({total / 60:.2f} min)  〔{kind}〕")
    if a.draft:
        print("说明   : 画面草稿，无声音；字幕时刻为估算值，配音后用 preview.html 复核音画同步")
    elif estimated:
        print("WARN 当前 timeline.json 是草稿估算值，不是配音产物；"
              "音画同步检查请先跑 scripts/build_voice.py")
    if not (project / "voice" / "track.wav").exists() and not a.draft:
        print("WARN 缺少 voice/track.wav，预览页只有画面（走内部时钟）")
    print(f"用法  : 浏览器打开 {a.name}；空格播放，←/→ 跳 2 秒，, . 逐帧")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
