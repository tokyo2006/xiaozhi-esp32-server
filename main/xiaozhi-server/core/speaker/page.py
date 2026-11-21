"""声纹管理页（单文件 HTML + 原生 JS，无构建步骤）。"""

PAGE_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>小鸭 · 声纹管理</title>
<style>
 :root{color-scheme:light dark}
 body{font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;margin:0;background:#0f1419;color:#e6edf3}
 header{padding:20px 24px;border-bottom:1px solid #26303a}
 h1{font-size:20px;margin:0}
 main{max-width:860px;margin:0 auto;padding:20px 24px 60px}
 .card{border:1px solid #26303a;border-radius:10px;padding:16px;margin:0 0 14px;background:#151b22}
 .row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
 .grow{flex:1;min-width:220px}
 .muted{color:#8b98a5;font-size:13px}
 button{border:1px solid #2f81f7;background:#1f6feb;color:#fff;border-radius:6px;padding:7px 12px;font-size:14px;cursor:pointer}
 button.ghost{background:transparent;color:#2f81f7}
 button.danger{background:transparent;border-color:#da3633;color:#ff7b72}
 button:disabled{opacity:.45;cursor:not-allowed}
 input,textarea{width:100%;box-sizing:border-box;background:#0d1117;border:1px solid #30363d;border-radius:6px;color:#e6edf3;padding:8px 10px;font:inherit}
 label{display:block;margin:8px 0 4px;font-size:13px;color:#8b98a5}
 .pill{display:inline-block;border:1px solid #30363d;border-radius:999px;padding:1px 8px;font-size:12px;color:#8b98a5}
 #log{white-space:pre-wrap;font-size:13px;color:#8b98a5;margin-top:8px;min-height:20px}
</style>
</head>
<body>
<header><h1>小鸭 · 声纹管理</h1></header>
<main>
  <div id="people"></div>
  <div class="card">
    <strong>新增 / 编辑成员</strong>
    <label>称呼</label><input id="name" placeholder="例如：爸爸">
    <label>个人信息（职业、爱好、习惯）</label>
    <textarea id="desc" rows="2" placeholder="例如：程序员，喜欢喝美式，怕辣"></textarea>
    <div class="row" style="margin-top:10px">
      <button id="save">保存并开始录音</button>
      <button id="new" class="ghost">＋ 新建成员</button>
      <button id="rec" class="ghost" disabled>● 开始录音</button>
      <span class="pill" id="recState">未录音</span>
      <span class="muted" id="samples"></span>
    </div>
    <div class="row" style="margin-top:6px">
      <span class="muted">麦克风</span>
      <select id="mic" style="max-width:280px"></select>
    </div>
    <div class="row" style="margin-top:6px">
      <input type="file" id="file" accept=".wav,audio/wav" style="max-width:260px">
      <span class="muted">或上传 WAV 文件（16kHz 单声道最佳）</span>
    </div>
    <div id="prompt" class="muted" style="margin-top:10px"></div>
    <div id="log"></div>
    <div id="clips"></div>
  </div>
  <div class="card">
    <strong>测试识别</strong>
    <div class="row" style="margin-top:10px">
      <button id="testRec" class="ghost">● 录一句测试</button>
      <span class="muted">录完会显示与每个人的相似度，用来校准阈值</span>
    </div>
    <div id="scores"></div>
  </div>
</main>
<script>
const TOKEN = new URLSearchParams(location.search).get('token') || '';
function url(path){ return path + (TOKEN ? (path.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN) : ''); }
const $ = (id) => document.getElementById(id);
const SENTENCES = [
  '今天天气不错，我准备出门走走。',
  '我喜欢喝美式咖啡，不加糖也不加奶。',
  '周末我们一起去公园看看花吧。',
  '晚上八点记得提醒我开会。',
  '这本书我读到第三章了，情节很有意思。',
  '外面好像要下雨了，记得带伞。'
];
function pickSentence(){
  const s = SENTENCES[Math.floor(Math.random() * SENTENCES.length)];
  $('prompt').textContent = '请念：' + s;
  return s;
}
let currentId = null;
let mediaStream = null, recorder = null, chunks = [];
const log = (m) => { $('log').textContent = m; };

async function api(path, opts){
  const res = await fetch(url(path), opts);
  if(!res.ok){ throw new Error((await res.json().catch(()=>({}))).error || res.status); }
  return res.json();
}

async function refresh(){
  const data = await api('/speakers/api/list');
  if(data.available === false){ log('声纹模型未安装，录音无法使用（服务端检查 voiceprint.model_path）'); }
  const box = $('people');
  box.innerHTML = '';
  if(!data.people.length){ box.innerHTML = '<div class="card muted">还没有登记任何人。先创建一个成员，再录 2~3 段声音。</div>'; return; }
  for(const p of data.people){
    const el = document.createElement('div');
    el.className = 'card';
    el.innerHTML = `<div class="row"><div class="grow"><strong>${esc(p.name)}</strong>
      <div class="muted">${esc(p.description || '（没有描述）')}</div></div>
      <span class="pill">${p.samples} 段</span></div>
      <div class="row" style="margin-top:10px">
        <button class="ghost" data-act="edit">追加声纹</button>
        <button class="ghost" data-act="board">用板子麦克风录</button>
        <button class="danger" data-act="del">删除</button>
      </div>`;
    el.querySelector('[data-act=edit]').onclick = () => selectPerson(p);
    el.querySelector('[data-act=board]').onclick = (ev) => recordFromBoard(p.id, ev.currentTarget);
    el.querySelector('[data-act=del]').onclick = async () => {
      if(!confirm('删除 ' + p.name + ' 及其所有声纹？')) return;
      await api('/speakers/api/people/' + p.id, {method:'DELETE'});
      if(currentId === p.id) resetForm();
      refresh();
    };
    box.appendChild(el);
  }
}

function esc(s){ return String(s||'').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function resetForm(){ currentId = null; $('name').value=''; $('desc').value=''; $('rec').disabled=true; $('samples').textContent=''; $('prompt').textContent=''; }
function selectPerson(p){ currentId = p.id; $('name').value=p.name; $('desc').value=p.description||''; $('rec').disabled=false; $('samples').textContent = '已录 ' + p.samples + ' 段'; log('正在为 ' + p.name + ' 追加声纹'); }

$('save').onclick = async () => {
  const name = $('name').value.trim();
  if(!name){ log('先填称呼'); return; }
  const body = {name, description:$('desc').value.trim()};
  if(currentId) body.id = currentId;
  const res = await api('/speakers/api/people', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  currentId = res.id; $('rec').disabled=false;
  log('已保存，请录 2~3 段（每段 2~6 秒）'); refresh();
};

async function refreshMics(){
  if(!canMic) return;
  try{
    // 先拿一次权限，否则设备名称是空的
    const probe = await navigator.mediaDevices.getUserMedia({audio:true});
    probe.getTracks().forEach(t => t.stop());
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'audioinput');
    const sel = $('mic');
    const saved = localStorage.getItem('duck_mic') || '';
    sel.innerHTML = devices.map(d => `<option value="${d.deviceId}">${esc(d.label || '麦克风')}</option>`).join('');
    if(saved && devices.some(d => d.deviceId === saved)) sel.value = saved;
    sel.onchange = () => localStorage.setItem('duck_mic', sel.value);
  }catch(e){}
}

async function startRecording(){
  if(!canMic) throw new Error('浏览器禁止在 HTTP 地址录音，请用 HTTPS 或换一种录入方式');
  const micId = $('mic') && $('mic').value;
  mediaStream = await navigator.mediaDevices.getUserMedia({audio: micId ? {deviceId:{exact:micId}} : true});
  const mime = ['audio/webm;codecs=opus','audio/webm','audio/mp4','audio/ogg']
    .find(m => window.MediaRecorder && MediaRecorder.isTypeSupported(m)) || '';
  recorder = new MediaRecorder(mediaStream, mime ? {mimeType: mime} : undefined);
  chunks = [];
  recorder.ondataavailable = e => { if(e.data.size) chunks.push(e.data); };
  recorder.start(200);  // 分片产生数据，避免刚开就停时一片空白
}
async function stopRecording(){
  const blob = await new Promise(resolve => {
    recorder.onstop = () => resolve(new Blob(chunks, {type: recorder.mimeType}));
    recorder.stop();
  });
  mediaStream.getTracks().forEach(t => t.stop());
  if(blob.size < 800) throw new Error('没有录到声音，请说 2 秒以上再停止');
  const buf = await blob.arrayBuffer();
  const ctx = new AudioContext();
  let audio;
  try{
    audio = await ctx.decodeAudioData(buf);
  }catch(e){
    try{ audio = await ctx.decodeAudioData(buf.slice(0)); }
    catch(e2){ ctx.close(); throw new Error('浏览器无法解码这段录音，请重录（或换 Chrome/Edge）'); }
  }
  const samples = downmix16k(audio);
  ctx.close();
  if(samples.length < 16000 * 1.2) throw new Error('录音太短，请说满 2 秒以上');
  return encodeWav(samples);
}
function downmix16k(audio){
  const src = audio.getChannelData(0);
  const ratio = audio.sampleRate / 16000;
  const out = new Float32Array(Math.floor(src.length / ratio));
  for(let i=0;i<out.length;i++) out[i] = src[Math.floor(i*ratio)];
  return out;
}
function encodeWav(samples){
  const buf = new ArrayBuffer(44 + samples.length*2), v = new DataView(buf);
  const str = (o,s) => { for(let i=0;i<s.length;i++) v.setUint8(o+i, s.charCodeAt(i)); };
  str(0,'RIFF'); v.setUint32(4, 36+samples.length*2, true); str(8,'WAVE'); str(12,'fmt ');
  v.setUint32(16,16,true); v.setUint16(20,1,true); v.setUint16(22,1,true);
  v.setUint32(24,16000,true); v.setUint32(28,32000,true); v.setUint16(32,2,true);
  v.setUint16(34,16,true); str(36,'data'); v.setUint32(40, samples.length*2, true);
  let o=44; for(const s of samples){ v.setInt16(o, Math.max(-1,Math.min(1,s))*0x7fff, true); o+=2; }
  return buf;
}
function addClip(wav, label){
  try{
    const blob = new Blob([wav], {type:'audio/wav'});
    const row = document.createElement('div');
    row.className = 'row';
    row.style.marginTop = '8px';
    row.innerHTML = '<span class="pill">' + esc(label) + '</span>';
    const audio = document.createElement('audio');
    audio.controls = true;
    audio.style.height = '32px';
    audio.src = URL.createObjectURL(blob);
    row.appendChild(audio);
    $('clips').prepend(row);
  }catch(e){}
}

async function uploadSample(wav, label){
  const fd = new FormData();
  fd.append('file', new Blob([wav], {type:'audio/wav'}), 'sample.wav');
  const res = await api('/speakers/api/people/' + currentId + '/samples', {method:'POST', body:fd});
  $('samples').textContent = '已录 ' + res.samples + ' 段';
  addClip(wav, '第 ' + res.samples + ' 段');
  if(res.consistency != null && res.consistency < 0.45){
    log('这段和已有录音差别较大（相似度 ' + res.consistency.toFixed(2) + '），建议重录或确认是同一人');
  }else{
    log('已录入第 ' + res.samples + ' 段');
  }
  refresh();
}

let recActive = false;
let recTimer = null;

async function finishEnrollRecording(){
  recActive = false;
  if(recTimer){ clearTimeout(recTimer); recTimer = null; }
  $('rec').textContent = '处理中…';
  $('rec').disabled = true;
  try{
    const wav = await stopRecording();
    $('recState').textContent = '已录好，正在上传…';
    await uploadSample(wav, '刚录的一段');
  }catch(e){ log('录音失败：' + e.message); }
  finally{ $('rec').disabled=false; $('rec').textContent='● 开始录音'; $('recState').textContent='未录音'; }
}

$('rec').onclick = async () => {
  if(!currentId){ log('先保存成员'); return; }
  if(recActive){ await finishEnrollRecording(); return; }
  try{
    pickSentence();
    await startRecording();
    recActive = true;
    $('rec').textContent = '■ 停止录音';
    $('recState').textContent = '录音中…照着上面的句子念，念完点「停止录音」';
    recTimer = setTimeout(() => { if(recActive) finishEnrollRecording(); }, 10000);
  }catch(e){ log('录音失败：' + e.message); recActive = false; }
};

let boardState = null;

async function recordFromBoard(personId, btn){
  if(boardState){
    if(boardState.personId !== personId){ log('正在为另一个人录音，请先停止'); return; }
    return stopBoardRecording();
  }
  try{
    const res = await api('/speakers/api/board-record/start', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({person_id: personId})
    });
    boardState = {token: res.token, personId: personId, btn: btn};
    btn.textContent = '■ 停止并保存';
    const sentence = pickSentence();
    log('正在用板子的麦克风录音，请照着上面的句子念；念完点「停止并保存」');
  }catch(e){ log('板子开始录音失败：' + e.message); }
}

async function stopBoardRecording(){
  if(!boardState) return;
  const {token, btn, personId} = boardState;
  if(btn){ btn.disabled = true; btn.textContent = '处理中…'; }
  try{
    const res = await api('/speakers/api/board-record/stop', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({token: token})
    });
    const bytes = Uint8Array.from(atob(res.audio), c => c.charCodeAt(0));
    addClip(bytes, '板子录的一段');
    $('samples').textContent = '已录 ' + res.samples + ' 段';
    if(res.consistency != null && res.consistency < 0.45){
      log('这段和已有声纹差别较大（' + res.consistency.toFixed(2) + '），建议重录');
    }else{
      log('已用板子录入第 ' + res.samples + ' 段');
    }
  }catch(e){ log('板子录音失败：' + e.message); }
  finally{ boardState = null; refresh(); }
}

let testRecActive = false;
let testTimer = null;

async function finishTestRecording(){
  testRecActive = false;
  if(testTimer){ clearTimeout(testTimer); testTimer = null; }
  $('testRec').textContent = '处理中…';
  $('testRec').disabled = true;
  try{
    const wav = await stopRecording();
    const fd = new FormData();
    fd.append('file', new Blob([wav], {type:'audio/wav'}), 'test.wav');
    const res = await api('/speakers/api/identify', {method:'POST', body:fd});
    const rows = res.scores.length ? res.scores.map(s => `<div class="row"><span class="grow">${esc(s.name)}</span><span class="pill">${s.score.toFixed(3)}</span></div>`).join('') : '<div class="muted">还没有登记任何人</div>';
    $('scores').innerHTML = rows + `<div class="muted" style="margin-top:8px">阈值 ${res.threshold}，最佳匹配：${res.best ? esc(res.best.name) : '未知'}</div>`;
  }catch(e){ log('测试失败：' + e.message); }
  finally{ $('testRec').textContent = '● 录一句测试'; $('testRec').disabled = false; }
}

$('testRec').onclick = async () => {
  if(testRecActive){ await finishTestRecording(); return; }
  try{
    await startRecording();
    testRecActive = true;
    $('testRec').textContent = '■ 停止并测试';
    log('测试录音中…说完点「停止并测试」');
    testTimer = setTimeout(() => { if(testRecActive) finishTestRecording(); }, 10000);
  }catch(e){ log('测试录音失败：' + e.message); testRecActive = false; }
};

const canMic = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
if(!canMic){
  $('rec').disabled = true; $('testRec').disabled = true;
  log('当前是 HTTP 局域网地址，浏览器禁止调用麦克风。请改用「用鸭子的麦克风录」或上传 WAV；也可以用 HTTPS 端口打开本页。');
}
refreshMics();
$('file').onchange = async (e) => {
  const f = e.target.files[0]; if(!f) return;
  if(!currentId){ log('先保存成员再上传'); return; }
  if(!f.name.toLowerCase().endsWith('.wav')){ log('只支持 WAV 文件（手机录音多为 m4a，暂不支持）'); return; }
  try{ const buf = await f.arrayBuffer(); await uploadSample(buf, f.name); }
  catch(err){ log('上传失败：' + err.message); }
};
refresh();
</script>
</body>
</html>
"""
