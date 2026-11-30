const $ = id => document.getElementById(id);
const token = new URLSearchParams(location.search).get('token');
const url = (path, params = {}) => path + '?' + new URLSearchParams({token, ...params});
const clone = value => JSON.parse(JSON.stringify(value));
const source = $('source'), sourceCtx = source.getContext('2d');
const portrait = $('portrait'), ctx = portrait.getContext('2d');
const background = document.createElement('canvas');
background.width = 270; background.height = 480;
const bg = background.getContext('2d');
let meta, profile, frame, drag, request = 0, timer, revision = 0, tab = 'vertical';
let undoStack = [], redoStack = [], textBounds = [];
const captionFields = ['x', 'y', 'width', 'font_size', 'max_lines'];
const textKeys = ['title', 'subtitle', 'popup'];
const activeLayout = () => tab === 'origin' ? profile.origin.caption_layout : profile.caption_layout;
const canvasWidth = () => tab === 'origin' ? profile.origin.width : 1080;
const canvasHeight = () => tab === 'origin' ? profile.origin.height : 1920;
function setTab(value) {
    tab = value; drag = null; invalidate();
    $('views').classList.toggle('origin-mode', tab === 'origin');
    portrait.width = canvasWidth(); portrait.height = canvasHeight();
    $('verticalTab').classList.toggle('active', tab === 'vertical');
    $('originTab').classList.toggle('active', tab === 'origin');
    $('overlayPanel').hidden = $('backgroundPanel').hidden = tab === 'origin';
    $('canvasHeading').textContent = tab === 'origin' ? `Origin · ${canvasWidth()} × ${canvasHeight()}` : '竖屏成片 · 1080 × 1920';
    $('captionHeading').textContent = tab === 'origin' ? 'Origin · 独立字幕布局' : '1 · 竖屏字幕位置与换行';
    $('canvasNote').textContent = tab === 'origin' ? '保留原比例，只添加字幕；位置、字号与竖屏独立。' : '上下动态模糊填充；清晰画面自动铺满宽度。蓝框仅为定位辅助。';
    refresh();
}
$('verticalTab').onclick = () => setTab('vertical');
$('originTab').onclick = () => setTab('origin');
const captionHeight = c => Math.ceil(c.font_size * 1.3) * c.max_lines + 16;

async function api(path, body) {
    const response = await fetch(url(path), {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw Error(data.error || '操作失败');
    return data;
}

function invalidate() {
    revision++;
    $('result').pause(); $('result').hidden = true;
}

function changed(before) {
    if (JSON.stringify(before) !== JSON.stringify(profile)) {
        undoStack.push(before); redoStack = [];
        if (undoStack.length > 100) undoStack.shift();
        invalidate();
        $('status').textContent = '布局已修改，尚未保存。';
    }
    refresh();
}

function change(action) {
    const before = clone(profile); action(); changed(before);
}

function clamp() {
    const c = activeLayout();
    c.font_size = Math.max(24, Math.min(96, Math.round(c.font_size)));
    c.max_lines = Math.max(1, Math.min(4, Math.round(c.max_lines)));
    c.width = Math.max(160, Math.min(canvasWidth(), Math.round(c.width)));
    c.x = Math.max(0, Math.min(canvasWidth() - c.width, Math.round(c.x)));
    c.y = Math.max(0, Math.min(canvasHeight() - captionHeight(c), Math.round(c.y)));
    for (const key of textKeys) {
        const t = profile.overlay_layout[key];
        t.font_size = Math.max(24, Math.min(120, Math.round(t.font_size)));
        t.y = Math.max(0, Math.min(1920 - t.font_size, Math.round(t.y)));
    }
}

function refresh() {
    for (const field of captionFields) $('caption_' + field).value = activeLayout()[field];
    for (const key of textKeys) for (const field of ['y', 'font_size'])
        $(key + '_' + field).value = profile.overlay_layout[key][field];
    $('opacity').value = Math.round(profile.background_opacity * 100);
    $('opacityValue').textContent = $('opacity').value + '%';
    $('undo').disabled = !undoStack.length; $('redo').disabled = !redoStack.length;
    draw();
}

function wrapped(text, width) {
    const lines = [];
    for (const paragraph of text.split('\n')) {
        let line = '';
        for (const ch of paragraph) {
            if (line && ctx.measureText(line + ch).width > width) { lines.push(line); line = ''; }
            line += ch;
        }
        lines.push(line);
    }
    return lines;
}

function paintText(text, x, y, color) {
    ctx.strokeStyle = 'black'; ctx.lineWidth = 6; ctx.lineJoin = 'round';
    ctx.fillStyle = color; ctx.strokeText(text, x, y); ctx.fillText(text, x, y);
}

function draw() {
    if (!frame || !profile) return;
    source.width = frame.naturalWidth; source.height = frame.naturalHeight;
    sourceCtx.drawImage(frame, 0, 0);
    ctx.fillStyle = 'black'; ctx.fillRect(0, 0, canvasWidth(), canvasHeight());
    const w = frame.naturalWidth, h = frame.naturalHeight;
    textBounds = [];
    if (tab === 'origin') {
        ctx.drawImage(frame, 0, 0, canvasWidth(), canvasHeight());
    } else {
        const bw = Math.min(w, h * 9 / 16), bh = Math.min(h, w * 16 / 9);
        bg.clearRect(0, 0, 270, 480); bg.filter = 'blur(12px) saturate(70%)';
        bg.drawImage(frame, (w-bw)/2, (h-bh)/2, bw, bh, 0, 0, 270, 480);
        ctx.save(); ctx.globalAlpha = profile.background_opacity;
        ctx.drawImage(background, 0, 0, 1080, 1920); ctx.restore();
        const visible = Math.min(h, w * 1920 / 1080), dh = visible * 1080 / w;
        ctx.drawImage(frame, 0, (h-visible)/2, w, visible, 0, (1920-dh)/2, 1080, dh);
        ctx.textAlign = 'center'; ctx.textBaseline = 'top'; textBounds = [];
        for (const [key, text] of [['title', meta.drama_title], ['subtitle', meta.subtitle],
                                   ['popup', '这一步，他到底想干什么？']]) {
            const t = profile.overlay_layout[key]; ctx.font = `${t.font_size}px CaptionPreview`;
            const lines = String(text).split('\n');
            lines.forEach((line, i) => paintText(line, 540, t.y+i*Math.round(t.font_size*1.25),
                                                 key === 'popup' ? 'white' : '#FFCC00'));
            const width = Math.max(...lines.map(line => ctx.measureText(line).width));
            textBounds.push({key, x:540-width/2, y:t.y, width, height:lines.length*t.font_size*1.25});
        }
    }
    ctx.textAlign = 'center'; ctx.textBaseline = 'top';
    const c = activeLayout(), ch = captionHeight(c);
    ctx.font = `${c.font_size}px CaptionPreview`;
    wrapped($('captionSample').value, c.width-16).slice(0, c.max_lines).forEach((line, i) =>
        paintText(line, c.x+c.width/2, c.y+8+i*Math.ceil(c.font_size*1.3), '#FFCC00'));
    ctx.strokeStyle = '#68c7ff'; ctx.lineWidth = 5; ctx.setLineDash([16,10]);
    ctx.strokeRect(c.x, c.y, c.width, ch); ctx.setLineDash([]);
    ctx.fillStyle = '#68c7ff'; ctx.fillRect(c.x+c.width-14, c.y+ch-14, 28, 28);
}

async function seek(time) {
    const id = ++request;
    time = Math.max(0, Math.min(time, meta.info.duration-.05));
    $('seek').value = time; $('time').value = time.toFixed(2);
    const image = new Image();
    try {
        await new Promise((resolve, reject) => { image.onload = resolve; image.onerror = reject;
            image.src = url('/frame', {t: time}); });
        if (id === request) { frame = image; draw(); }
    } catch (_) { if (id === request) $('status').textContent = '截帧失败，请换个位置重试。'; }
}

for (const field of captionFields) $('caption_' + field).onchange = event => {
    const value = Number(event.target.value);
    if (Number.isFinite(value)) change(() => { activeLayout()[field] = value; clamp(); });
};
for (const key of textKeys) for (const field of ['y', 'font_size'])
    $(key + '_' + field).onchange = event => {
        const value = Number(event.target.value);
        if (Number.isFinite(value)) change(() => { profile.overlay_layout[key][field] = value; clamp(); });
    };
let opacityBefore;
$('opacity').onpointerdown = () => { opacityBefore = clone(profile); };
$('opacity').oninput = () => {
    if (!opacityBefore) opacityBefore = clone(profile);
    profile.background_opacity = Number($('opacity').value)/100; invalidate(); refresh();
};
$('opacity').onchange = () => { if (opacityBefore) changed(opacityBefore); opacityBefore = null; };
$('center').onclick = () => change(() => { activeLayout().x = Math.round((canvasWidth()-activeLayout().width)/2); });
$('captionSample').oninput = () => { invalidate(); draw(); };
$('undo').onclick = () => { if (!undoStack.length || drag) return;
    redoStack.push(clone(profile)); profile = undoStack.pop(); invalidate(); refresh(); };
$('redo').onclick = () => { if (!redoStack.length || drag) return;
    undoStack.push(clone(profile)); profile = redoStack.pop(); invalidate(); refresh(); };
document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && drag) { profile = drag.before; drag = null; refresh(); }
    if (/INPUT|TEXTAREA|SELECT/.test(event.target.tagName)) return;
    if ((event.ctrlKey || event.metaKey) && ['z','y'].includes(event.key.toLowerCase())) {
        event.preventDefault(); $(event.key.toLowerCase() === 'y' || event.shiftKey ? 'redo' : 'undo').click();
    }
});
function point(event) {
    const r = portrait.getBoundingClientRect();
    return {x:(event.clientX-r.left)*canvasWidth()/r.width, y:(event.clientY-r.top)*canvasHeight()/r.height};
}
portrait.onpointerdown = event => {
    const p = point(event), c = activeLayout();
    const resize = Math.abs(p.x-c.x-c.width)<40 && Math.abs(p.y-c.y-captionHeight(c))<60;
    const inside = p.x>=c.x && p.x<=c.x+c.width && p.y>=c.y && p.y<=c.y+captionHeight(c);
    const text = [...textBounds].reverse().find(t => p.x>=t.x && p.x<=t.x+t.width && p.y>=t.y && p.y<=t.y+t.height);
    if (!resize && !inside && !text) return;
    drag = {before:clone(profile), start:p, key:resize || inside ? 'caption' : text.key, resize};
    portrait.setPointerCapture(event.pointerId);
};
portrait.onpointermove = event => {
    if (!drag) return;
    const p = point(event), d = drag;
    if (d.key === 'caption') {
        const original = tab === 'origin' ? d.before.origin.caption_layout : d.before.caption_layout, c = activeLayout();
        if (d.resize) c.width = original.width+p.x-d.start.x;
        else { c.x = original.x+p.x-d.start.x; c.y = original.y+p.y-d.start.y; }
    } else profile.overlay_layout[d.key].y = d.before.overlay_layout[d.key].y+p.y-d.start.y;
    clamp(); invalidate(); refresh();
};
portrait.onpointerup = () => { if (!drag) return; const before = drag.before; drag = null; changed(before); };
portrait.onpointercancel = () => { if (drag) { profile = drag.before; drag = null; refresh(); } };
$('seek').oninput = event => { clearTimeout(timer); timer = setTimeout(() => seek(Number(event.target.value)), 150); };
$('jump').onclick = () => seek(Number($('time').value));
const frameStep = () => { const [a,b=1] = String(meta.info.fps).split('/').map(Number); return b/a; };
$('previous').onclick = () => seek(Number($('time').value)-frameStep());
$('next').onclick = () => seek(Number($('time').value)+frameStep());
$('preview').onclick = async () => {
    $('preview').disabled = true; $('status').textContent = '正在生成 3 秒预览…';
    const currentRevision = revision;
    try {
        await api('/api/preview', {...profile, tab, time:Number($('time').value), caption_sample:$('captionSample').value});
        if (currentRevision !== revision) { $('status').textContent = '布局已变化，请重新生成预览。'; return; }
        $('result').src = url('/preview.mp4', {v:Date.now()}); $('result').hidden = false;
        $('status').textContent = '预览已生成；确认布局后保存。';
    } catch (error) { $('status').textContent = error.message; }
    finally { $('preview').disabled = false; }
};
$('save').onclick = async () => {
    $('save').disabled = true;
    try { await api('/api/save', profile); $('editor').hidden = true; $('complete').hidden = false; }
    catch (error) { $('status').textContent = error.message; $('save').disabled = false; }
};
$('cancel').onclick = async () => {
    try { await api('/api/cancel', {}); $('editor').hidden = true; $('complete').hidden = false;
        $('doneTitle').textContent = '本次处理已取消'; $('doneText').textContent = '可以关闭本页。'; }
    catch (error) { $('status').textContent = error.message; }
};
async function init() {
    meta = await (await fetch(url('/api/meta'))).json(); profile = meta.profile;
    $('summary').textContent = `${meta.drama_title} · 本批 ${meta.batch_count} 条任务 · ${meta.info.width} × ${meta.info.height} · ${meta.profile_path}`;
    $('seek').max = meta.info.duration-.05; $('time').max = meta.info.duration-.05;
    $('duration').textContent = '/ '+Math.floor(meta.info.duration)+' 秒';
    if (meta.configure_only) {
        $('save').textContent = '保存配置（本次不制作）';
        $('doneText').textContent = '布局已保存。本次没有启动制作或上传，可以关闭本页。';
    }
    await document.fonts.load('64px CaptionPreview'); refresh();
    await seek(Math.min(60, Math.max(0, meta.info.duration-.05)));
}
init().catch(error => { $('status').textContent = error.message; });
