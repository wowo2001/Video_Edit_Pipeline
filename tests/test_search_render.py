import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

from core.path import ProjectPaths
from core.utils import read_json, write_json
from pipeline.search_layout import (default_search_profile, search_profile_path,
                                    search_layout_server)
from pipeline.source_preprocess import probe_source, save_json
from search import SearchPipeline, prepare_search_profiles, main


class SearchProfileTests(unittest.TestCase):
    def test_existing_search_config_never_reads_main_or_opens_window(self):
        profile = default_search_profile('测试剧', {'width': 640, 'height': 480})
        profile['caption_layout']['y'] = 1000
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'search.json'
            save_json(path, profile)
            with patch('search.search_profile_path', return_value=path), \
                    patch('search.choose_search_profile') as choose, \
                    patch('search.PostgresClient') as database, patch('search.S3') as s3:
                result = prepare_search_profiles([{'剧名': '测试剧', '场景': [7]}])
            self.assertEqual(result['测试剧'], profile)
            choose.assert_not_called()
            database.assert_not_called()
            s3.assert_not_called()
        self.assertEqual(search_profile_path('测试剧').parent, Path('work/search_profiles'))

    def test_missing_profile_uses_first_scene_id_even_with_different_drama_title(self):
        profile = default_search_profile('测试剧', {'width': 640, 'height': 480})
        tasks = [{'剧名': '测试剧', '场景': [7], '标题': '第一条问题'},
                 {'剧名': '测试剧', '场景': [8], '标题': '第二条问题'}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'search.json'
            with patch('search.search_profile_path', return_value=path), \
                    patch('search.PostgresClient') as database, patch('search.S3'), \
                    patch('search.download_s3_video', return_value='master.mp4') as download, \
                    patch('search.choose_search_profile', return_value=profile) as choose:
                database.return_value.search_scene_by_id.return_value = (7, '数据库中的另一剧名', 's3://bucket/master.mp4')
                result = prepare_search_profiles(tasks)
            database.return_value.search_scene_by_id.assert_called_once_with(7)
            download.assert_called_once()
            choose.assert_called_once_with('master.mp4', '测试剧', path, batch_count=2, subtitle='第一条问题')
            self.assertEqual(result['测试剧'], profile)

    def test_cancel_stops_batch_without_saving_default_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'missing.json'
            with patch('search.search_profile_path', return_value=path), \
                    patch('search.PostgresClient') as database, patch('search.S3'), \
                    patch('search.download_s3_video', return_value='master.mp4'), \
                    patch('search.choose_search_profile', return_value=None):
                database.return_value.search_scene_by_id.return_value = (7, '测试剧', 's3://bucket/master.mp4')
                with self.assertRaises(KeyboardInterrupt):
                    prepare_search_profiles([{'剧名': '测试剧', '场景': [7]}])
            self.assertFalse(path.exists())

    def test_configure_only_never_starts_production(self):
        with tempfile.TemporaryDirectory() as directory:
            tasks = Path(directory)/'tasks.json'
            write_json([{'剧名': '测试剧', '场景': [7]}], tasks)
            with patch('search.prepare_search_profiles', return_value={}) as prepare, \
                    patch('search.SearchPipeline') as pipeline:
                main(['--tasks', str(tasks), '--configure-only'])
            self.assertTrue(prepare.call_args.kwargs['edit'])
            pipeline.assert_not_called()

    def test_edit_loads_existing_search_layout_into_both_tabs(self):
        profile = default_search_profile('测试剧', {'width': 640, 'height': 480})
        profile['origin']['caption_layout']['y'] = 40
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'search.json'
            save_json(path, profile)
            with patch('search.search_profile_path', return_value=path), \
                    patch('search.PostgresClient') as database, patch('search.S3'), \
                    patch('search.download_s3_video', return_value='master.mp4'), \
                    patch('search.choose_search_profile', return_value=profile) as choose:
                database.return_value.search_scene_by_id.return_value = (7, '测试剧', 's3://bucket/master.mp4')
                prepare_search_profiles([{'剧名': '测试剧', '场景': [7]}], edit=True)
            self.assertEqual(choose.call_args.kwargs['initial'], profile)
            self.assertTrue(choose.call_args.kwargs['configure_only'])

    def test_layout_window_previews_prepared_video_and_saves_only_layout(self):
        info = {'width': 640, 'height': 480, 'fps': '25/1', 'duration': 100, 'has_audio': True}
        with tempfile.TemporaryDirectory() as directory, \
                patch('pipeline.search_layout.probe_source', return_value=info), \
                patch('pipeline.search_layout.render_final_video') as render:
            path = Path(directory)/'search.json'
            source = Path(directory)/'prepared.mp4'
            server, state = search_layout_server(source, '测试剧', path)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                profile = default_search_profile('测试剧', {'width': 640, 'height': 480})
                profile['caption_layout']['y'] = 1100
                profile['overlay_layout']['title']['y'] = 220
                profile['background_opacity'] = .3
                body = {**profile, 'time': 12, 'crop': {'width': .5}, 'blur_regions': [1]}
                for endpoint in ('preview', 'save'):
                    url = state['url'].replace('/?token=', f'/api/{endpoint}?token=')
                    request = Request(url, data=json.dumps(body).encode(),
                                      headers={'Content-Type': 'application/json'})
                    with urlopen(request, timeout=5) as response:
                        self.assertTrue(json.load(response)['ok'])
                self.assertEqual(render.call_args.args[0], source.resolve())
                self.assertEqual(render.call_args.kwargs['source_start'], 12)
                self.assertEqual(render.call_args.kwargs['source_duration'], 3)
                self.assertEqual(render.call_args.kwargs['speed'], 1)
                self.assertEqual(render.call_args.kwargs['text_layout'], profile['overlay_layout'])
                self.assertEqual(read_json(path), profile)
                self.assertTrue(state['done'].is_set())
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=5)


class SearchRenderTests(unittest.TestCase):
    def test_download_retains_s3_master_without_standardization(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = ProjectPaths(directory)
            paths.search_download_cache = Path(directory)/'cache'
            scenes = [{'scene_id': 7, 'video_url': 's3://bucket/source.mp4'},
                      {'scene_id': 8, 'video_url': 's3://bucket/source.mp4'}]
            write_json(scenes, paths.scene_selected_subtitle)
            pipeline = SearchPipeline.__new__(SearchPipeline)
            pipeline.paths = paths
            pipeline.s3 = Mock()
            pipeline.s3.download_file.side_effect = lambda url, target: Path(target).write_bytes(b'prepared master')
            with patch('pipeline.download.encode_to_standard') as encode:
                pipeline._download_scene_sources()
            encode.assert_not_called()
            pipeline.s3.download_file.assert_called_once()
            media = read_json(paths.media)['search']['scenes']
            self.assertEqual(media['7']['source_video_path'], media['8']['source_video_path'])
            self.assertEqual(Path(media['7']['source_video_path']).read_bytes(), b'prepared master')

    def test_final_render_uses_search_layout_clean_source_and_normal_speed(self):
        with tempfile.TemporaryDirectory() as directory:
            pipeline = SearchPipeline.__new__(SearchPipeline)
            pipeline.paths = ProjectPaths(directory)
            pipeline.render_profile = default_search_profile('测试剧', {'width': 640, 'height': 480})
            pipeline.render_profile['caption_layout']['y'] = 1000
            pipeline.render_profile['overlay_layout']['title']['font_size'] = 60
            pipeline.background_music = 'test music'
            pipeline.background_music_volume = .12
            write_json({'search': {'concatenated_video_path': 'concat.mp4',
                'final_subtitles': {'srt_path': 'final.srt'}}}, pipeline.paths.media)
            music = {'path': Path('music.mp3'), 'default_volume': .08}
            with patch('search.resolve_background_music', return_value=music), \
                    patch('search.render_final_video', return_value={'path': 'final.mp4'}) as render:
                pipeline._prepare_post_processing_video()
                pipeline._render_final_video('测试剧', '为什么不走', [])
            args, kwargs = render.call_args
            self.assertEqual(args[0], 'concat.mp4')
            self.assertEqual(args[5], pipeline.render_profile['caption_layout'])
            self.assertEqual(kwargs['text_layout'], pipeline.render_profile['overlay_layout'])
            self.assertEqual(kwargs['speed'], 1)
            self.assertEqual(kwargs['music_volume'], .12)
            media = read_json(pipeline.paths.media)['search']
            self.assertEqual(media['subtitle_source_video_path'], 'concat.mp4')
            self.assertEqual(media['render']['speed'], 1)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires FFmpeg')
class SearchRenderIntegrationTests(unittest.TestCase):
    def test_vertical_and_origin_use_independent_positions_and_keep_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = ProjectPaths(Path(directory)/"测试's")
            log = paths.root/'ffmpeg.log'
            with log.open('w', encoding='utf-8') as output:
                subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'color=c=0x103050:s=640x480:r=25:d=2.4', '-f', 'lavfi', '-i',
                    'sine=frequency=440:sample_rate=48000:duration=2.4', '-c:v', 'libx264',
                    '-preset', 'ultrafast', '-c:a', 'aac', '-shortest', str(paths.concatenated_video)],
                    stdout=output, stderr=output, check=True)
            paths.final_subtitles['srt'].write_text(
                '1\n00:00:00,400 --> 00:00:01,800\n为什么他还要回来？\n\n', encoding='utf-8')
            pipeline = SearchPipeline.__new__(SearchPipeline)
            pipeline.paths = paths
            pipeline.render_profile = default_search_profile('测试剧', {'width': 640, 'height': 480})
            pipeline.render_profile['caption_layout']['y'] = 1600
            pipeline.render_profile['origin']['caption_layout']['y'] = 60
            pipeline.background_music = pipeline.background_music_volume = None
            write_json({'search': {'concatenated_video_path': str(paths.concatenated_video),
                'final_subtitles': {'srt_path': str(paths.final_subtitles['srt'])}}}, paths.media)
            pipeline._render_final_video('测试剧', '为什么他不走', [])
            original = pipeline._export_original_video('为什么他不走')
            vertical_info, origin_info = probe_source(paths.final_video), probe_source(original)
            self.assertEqual((vertical_info['width'], vertical_info['height']), (1080, 1920))
            self.assertEqual((origin_info['width'], origin_info['height']), (640, 480))
            for info in (vertical_info, origin_info):
                self.assertAlmostEqual(info['duration'], 2.4, delta=.15)
                self.assertTrue(info['has_audio'])
            frame = paths.root/'origin.png'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', '0.8', '-i', str(original),
                '-frames:v', '1', str(frame)], check=True, capture_output=True)
            from PIL import Image
            with Image.open(frame) as image:
                yellow = sum(r > 180 and g > 100 and b < 90
                             for r, g, b in image.convert('RGB').crop((0, 60, 640, 160)).getdata())
            self.assertGreater(yellow, 100, 'Origin 应使用自己的顶部坐标，不跟随竖屏底部坐标')


if __name__ == '__main__':
    unittest.main()
