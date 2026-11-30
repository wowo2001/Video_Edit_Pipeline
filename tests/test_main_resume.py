import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.llm_cost import record_llm_usage
from core.path import ProjectPaths
from core.utils import read_json, write_json
from pipeline.main_metadata import load_metadata, save_metadata
from pipeline.pipeline import AutoVideoPipeline, MAIN_STEPS


METHODS = (
    '_prepare_source', '_extract_audio', '_separate_vocals', '_transcribe', '_diarize',
    '_recognise_speaker', '_generate_story', '_generate_script', '_generate_script_tts',
    '_cut_script_videos', '_mix_script_audio', '_concat_script_videos', '_postprocess',
    '_upload_source', '_save_database', '_upload_drive',
)


class MainResumeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.paths = ProjectPaths(Path(directory.name))
        self.pipeline = AutoVideoPipeline(self.paths)
        self.calls = []
        self.failure = None
        self.methods = {}
        for (name, _), method in zip(MAIN_STEPS, METHODS):
            def action(*args, step=name):
                state = load_metadata(self.paths)['pipeline']
                self.assertEqual(state['next_step'], step)
                self.assertEqual(state['status'], 'running')
                self.calls.append(step)
                if self.failure == step:
                    raise RuntimeError('injected failure')
                # A step may save metadata itself; checkpoint writes must keep it.
                metadata = load_metadata(self.paths)
                metadata['render']['subtitle'] = step
                save_metadata(self.paths, metadata)
            self.methods[method] = Mock(side_effect=action)
            patcher = patch.object(self.pipeline, method, self.methods[method])
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch('pipeline.pipeline.validate_profile')
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_pipeline(self, upload=True):
        self.pipeline.run('https://example.test/video', '测试剧', 1, upload=upload,
                          preprocess_profile={})

    def test_fresh_run_records_each_step_and_drive_is_last(self):
        self.run_pipeline()
        self.assertEqual(self.calls, [name for name, _ in MAIN_STEPS])
        metadata = load_metadata(self.paths)
        self.assertEqual(metadata['pipeline'], {
            'status': 'completed', 'next_step': None, 'error': None})
        self.assertEqual(metadata['render']['subtitle'], 'drive_upload')
        self.assertEqual(metadata['drama_title'], '测试剧')
        self.assertEqual(metadata['episode'], 1)
        # No mocked step made any media files. Completion depends only on the checkpoint.
        self.calls.clear()
        before = self.paths.llm_cost_report.read_bytes()
        self.pipeline.run('unused', '测试剧', 1, upload=True)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.paths.llm_cost_report.read_bytes(), before)

    def test_failed_whole_steps_resume_without_repeating_earlier_steps(self):
        for failed in ('demucs', 'tts', 's3_upload', 'database', 'drive_upload'):
            with self.subTest(step=failed):
                self.calls.clear()
                metadata = load_metadata(self.paths)
                metadata.pop('pipeline', None)
                save_metadata(self.paths, metadata)
                self.failure = failed
                with self.assertRaisesRegex(RuntimeError, 'injected failure'):
                    self.run_pipeline()
                self.assertEqual(load_metadata(self.paths)['pipeline'], {
                    'status': 'failed', 'next_step': failed, 'error': 'injected failure'})
                record_llm_usage(self.paths.llm_cost_report, 'openai', 'old-call',
                                 'gpt-6.1-sol', {'prompt_tokens': 10, 'completion_tokens': 20})
                old_calls = read_json(self.paths.llm_cost_report)['calls']
                self.failure = None
                self.calls.clear()
                self.run_pipeline()
                names = [name for name, _ in MAIN_STEPS]
                self.assertEqual(self.calls, names[names.index(failed):])
                self.assertEqual(read_json(self.paths.llm_cost_report)['calls'], old_calls)
                self.assertEqual(load_metadata(self.paths)['pipeline']['status'], 'completed')

    def test_running_checkpoint_survives_process_disappearing(self):
        metadata = load_metadata(self.paths)
        metadata['pipeline'] = {'status': 'running', 'next_step': 'database', 'error': None}
        save_metadata(self.paths, metadata)
        self.run_pipeline()
        self.assertEqual(self.calls, ['database', 'drive_upload'])

    def test_no_upload_leaves_drive_pending_for_later_run(self):
        self.run_pipeline(upload=False)
        self.assertEqual(load_metadata(self.paths)['pipeline']['next_step'], 'drive_upload')
        self.assertEqual(load_metadata(self.paths)['pipeline']['status'], 'ready')
        self.assertNotIn('drive_upload', self.calls)
        self.calls.clear()
        self.run_pipeline()
        self.assertEqual(self.calls, ['drive_upload'])

    def test_interrupted_metadata_write_keeps_previous_checkpoint_readable(self):
        metadata = load_metadata(self.paths)
        metadata['pipeline'] = {'status': 'running', 'next_step': 'tts', 'error': None}
        save_metadata(self.paths, metadata)
        before = self.paths.metadata.read_bytes()

        def interrupted_write(data, destination):
            Path(destination).write_text('{partial', encoding='utf-8')
            raise OSError('interrupted write')

        with patch('pipeline.main_metadata.write_json', side_effect=interrupted_write):
            with self.assertRaisesRegex(OSError, 'interrupted write'):
                save_metadata(self.paths, {'pipeline': {'next_step': 'cut'}})
        self.assertEqual(self.paths.metadata.read_bytes(), before)
        self.assertEqual(load_metadata(self.paths)['pipeline']['next_step'], 'tts')


class DriveResumeTests(unittest.TestCase):
    def test_reserved_id_is_saved_before_upload_and_reused_after_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = ProjectPaths(folder)
            paths.final_video.write_bytes(b'video')
            write_json({'main': {'final_video_path': str(paths.final_video)}}, paths.media)
            metadata = load_metadata(paths)
            metadata['render']['subtitle'] = '副标题'
            metadata['pipeline'] = {'status': 'running', 'next_step': 'drive_upload', 'error': None}
            save_metadata(paths, metadata)
            pipeline = AutoVideoPipeline(paths)

            def timeout(*args, **kwargs):
                self.assertEqual(load_metadata(paths)['drive']['file_id'], 'reserved-id')
                raise TimeoutError('response lost')

            with patch('pipeline.pipeline.reserve_drive_file_id', return_value='reserved-id') as reserve, \
                    patch('pipeline.pipeline.upload_to_drive', side_effect=timeout) as upload:
                with self.assertRaises(TimeoutError):
                    pipeline._upload_drive('测试剧', 1)
                upload.side_effect = None
                upload.return_value = 'reserved-id'
                pipeline._upload_drive('测试剧', 1)
            reserve.assert_called_once()
            self.assertEqual(upload.call_args.kwargs['file_id'], 'reserved-id')
            self.assertEqual(load_metadata(paths)['drive']['status'], 'completed')

    def test_drive_conflict_updates_reserved_file_instead_of_creating_another(self):
        from googleapiclient.errors import HttpError
        from httplib2 import Response
        from services.google_drive import upload_to_drive

        service = Mock()
        service.files.return_value.create.return_value.execute.side_effect = HttpError(
            Response({'status': '409'}), b'{"error":{"message":"already exists"}}')
        service.files.return_value.update.return_value.execute.return_value = {'id': 'reserved-id'}
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder)/'video.mp4'
            video.write_bytes(b'video')
            with patch('services.google_drive._drive_service', return_value=service), \
                    patch('services.google_drive.MediaFileUpload'):
                result = upload_to_drive(video, file_id='reserved-id')
        self.assertEqual(result, 'reserved-id')
        self.assertEqual(service.files.return_value.create.call_args.kwargs['body']['id'], 'reserved-id')
        self.assertEqual(service.files.return_value.update.call_args.kwargs['fileId'], 'reserved-id')


if __name__ == '__main__':
    unittest.main()
