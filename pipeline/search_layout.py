"""Per-drama Search layouts and a preview of already prepared S3 masters."""
import copy
import hashlib
import json
import math
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import subprocess

from core.captions import (DEFAULT_CAPTION_LAYOUT, DEFAULT_BACKGROUND_OPACITY, caption_box_height,
                           write_caption_ass, read_srt, burn_box_captions,
                           overlay_layout, validate_caption_layout, validate_background_opacity)
from core.ffmpeg import FONT_PATH
from core.utils import safe_filename
from pipeline.final_render import render_final_video
from pipeline.source_preprocess import save_json, probe_source

PAGE = Path(__file__).resolve().parents[1] / 'ui_pages/search_layout.html'


def search_profile_path(drama_title):
    suffix = hashlib.sha256(drama_title.encode()).hexdigest()[:10]
    return Path('work/search_profiles') / f'{safe_filename(drama_title)[:60]}_{suffix}.json'


def default_search_profile(drama_title, info):
    width, height = info['width'], info['height']
    size = max(24, min(96, round(width*.05)))
    origin_layout = {'x': round(width*.06), 'y': 0, 'width': round(width*.88),
                     'font_size': size, 'max_lines': 2}
    origin_layout['y'] = max(0, height-caption_box_height(origin_layout)-round(height*.04))
    return {'version': 1, 'drama_title': drama_title,
            'caption_layout': dict(DEFAULT_CAPTION_LAYOUT), 'overlay_layout': overlay_layout(),
            'background_opacity': DEFAULT_BACKGROUND_OPACITY,
            'origin': {'width': width, 'height': height, 'caption_layout': origin_layout}}


def validate_search_profile(profile, drama_title):
    if not isinstance(profile, dict) or profile.get('version') != 1:
        raise ValueError('Search 布局配置版本无效')
    if profile.get('drama_title') != drama_title:
        raise ValueError('Search 布局配置的剧名与任务不一致')
    validate_caption_layout(profile['caption_layout'])
    overlay_layout(profile['overlay_layout'])
    validate_background_opacity(profile['background_opacity'])
    origin = profile['origin']
    size = origin['width'], origin['height']
    if any(type(value) is not int or value <= 0 for value in size):
        raise ValueError('Origin 参考画面尺寸无效')
    validate_caption_layout(origin['caption_layout'], size)
    return profile


def render_origin_captions(source, destination, srt, origin, ass_path, **options):
    write_caption_ass(read_srt(srt), ass_path, origin['caption_layout'],
                      canvas_size=(origin['width'], origin['height']))
    burn_box_captions(source, destination, ass_path, **options)


def search_layout_server(source, drama_title, profile_path, *, initial=None, batch_count=1,
                         subtitle='副标题预览', configure_only=False):
    source, profile_path = Path(source).resolve(), Path(profile_path)
    info = probe_source(source)
    initial = copy.deepcopy(initial or default_search_profile(drama_title, info))
    validate_search_profile(initial, drama_title)
    token = secrets.token_urlsafe(24)
    state = {'done': threading.Event(), 'profile': None, 'cancelled': False}
    preview_path = profile_path.parent / 'preview' / f'{profile_path.stem}.mp4'
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, body, content_type='application/json; charset=utf-8', status=200):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            query = parse_qs(urlparse(self.path).query)
            return secrets.compare_digest(query.get('token', [''])[0], token)

        def do_GET(self):
            if not self.authorized():
                return self.respond({'error': '无效的工具访问地址'}, status=403)
            parsed = urlparse(self.path)
            try:
                if parsed.path == '/':
                    return self.respond(PAGE.read_text(encoding='utf-8').replace('__TOKEN__', token).encode(),
                                        'text/html; charset=utf-8')
                if parsed.path == '/search_layout.js':
                    return self.respond(PAGE.with_suffix('.js').read_bytes(), 'text/javascript; charset=utf-8')
                if parsed.path == '/caption-font.otf':
                    return self.respond(FONT_PATH.read_bytes(), 'font/otf')
                if parsed.path == '/api/meta':
                    return self.respond({'drama_title': drama_title, 'subtitle': subtitle,
                        'batch_count': batch_count, 'info': info, 'profile': initial,
                        'profile_path': str(profile_path.resolve()), 'configure_only': configure_only})
                if parsed.path == '/frame':
                    query = parse_qs(parsed.query)
                    time = float(query.get('t', ['0'])[0])
                    if not math.isfinite(time):
                        raise ValueError('预览时间无效')
                    time = max(0, min(time, info['duration']-.05))
                    frame = subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(time),
                        '-i', str(source), '-frames:v', '1', '-vf',
                        f"scale={min(1280, info['width'])}:-2,setsar=1", '-f', 'image2pipe',
                        '-c:v', 'mjpeg', 'pipe:1'], capture_output=True, timeout=60, check=True).stdout
                    return self.respond(frame, 'image/jpeg')
                if parsed.path == '/preview.mp4' and preview_path.is_file():
                    # A three-second preview stays small; the browser can seek the full response.
                    return self.respond(preview_path.read_bytes(), 'video/mp4')
                return self.respond({'error': '没有此资源'}, status=404)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:
                self.respond({'error': str(error)}, status=400)

        def do_POST(self):
            if not self.authorized():
                return self.respond({'error': '无效的工具访问地址'}, status=403)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 65536:
                    raise ValueError('请求大小无效')
                body = json.loads(self.rfile.read(length))
                route = urlparse(self.path).path
                if route == '/api/cancel':
                    state['cancelled'] = True
                    self.respond({'ok': True})
                    state['done'].set()
                    return
                # Only layout fields can be saved: there is no crop/mask/encoding recipe.
                profile = {'version': 1, 'drama_title': drama_title,
                    'caption_layout': body['caption_layout'],
                    'overlay_layout': overlay_layout(body['overlay_layout']),
                    'background_opacity': body['background_opacity'], 'origin': body['origin']}
                validate_search_profile(profile, drama_title)
                if route == '/api/save':
                    save_json(profile_path, profile)
                    state['profile'] = profile
                    self.respond({'ok': True})
                    state['done'].set()
                    return
                if route == '/api/preview':
                    with lock:
                        time = float(body.get('time', 0))
                        if not math.isfinite(time):
                            raise ValueError('预览时间无效')
                        time = max(0, min(time, max(0, info['duration']-3)))
                        sample = str(body.get('caption_sample', '为什么他还要主动回到这里？'))[:2000]
                        srt = preview_path.with_suffix('.srt')
                        srt.write_text('1\n00:00:00,000 --> 00:00:03,000\n'+sample+'\n\n', encoding='utf-8')
                        if body.get('tab') == 'origin':
                            render_origin_captions(source, preview_path, srt, profile['origin'],
                                preview_path.with_suffix('.ass'), source_start=time, source_duration=3)
                        else:
                            render_final_video(source, preview_path, srt, drama_title, subtitle,
                                profile['caption_layout'], [{'start_time': 0, 'text': '这一步，他到底想干什么？'}],
                                speed=1, text_layout=profile['overlay_layout'],
                                background_opacity=profile['background_opacity'], source_start=time,
                                source_duration=3)
                    return self.respond({'ok': True})
                self.respond({'error': '没有此操作'}, status=404)
            except Exception as error:
                self.respond({'error': str(error)}, status=400)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    state['url'] = f'http://127.0.0.1:{server.server_port}/?token={token}'
    return server, state


def choose_search_profile(source, drama_title, profile_path, **options):
    server, state = search_layout_server(source, drama_title, profile_path, **options)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"Search 布局工具：{state['url']}", flush=True)
    action = '本次只保存配置，不制作或上传。' if options.get('configure_only') else '保存后继续整批任务。'
    print(action+'关闭网页不会自动跳过，可点击取消退出。', flush=True)
    try:
        webbrowser.open(state['url'])
        while not state['done'].wait(.5):
            pass
        if state['cancelled']:
            raise KeyboardInterrupt('已取消 Search 批处理')
        return state['profile']
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
