import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from core.demucs import _complete_audio, _demucs_workspace, extract_vocals_demucs


@unittest.skipUnless(shutil.which('ffprobe'), 'ffprobe is required')
class AudioCompletenessTests(unittest.TestCase):
    def test_complete_truncated_and_header_only_wav(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'vocals.wav'
            with wave.open(str(path), 'wb') as output:
                output.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
                output.writeframes(b'\0' * (44100 * 4 * 4))
            self.assertTrue(_complete_audio(path, 4))
            full = path.read_bytes()
            path.write_bytes(full[:44+44100*4*2])
            self.assertFalse(_complete_audio(path, 4))
            path.write_bytes(full[:44])
            self.assertFalse(_complete_audio(path, 4))


class DemucsCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name)/'source.mp3'
        self.source.write_bytes(b'source')
        self.workspace = _demucs_workspace(self.source)
        self.chunks = [self.workspace/'chunks'/f'chunk_{i:03d}.mp3' for i in range(2)]
        self.wavs = [self.workspace/'separated'/'htdemucs'/p.stem/'vocals.wav' for p in self.chunks]
        for chunk, wav in zip(self.chunks, self.wavs):
            chunk.parent.mkdir(parents=True, exist_ok=True)
            chunk.write_bytes(b'chunk')
            wav.parent.mkdir(parents=True, exist_ok=True)
            wav.write_bytes(b'complete')
        self.joined = self.workspace/'vocals.mp3'
        self.commands = []
        self.incomplete_generation = False

        def duration(path):
            path = Path(path)
            if path == self.source:
                return 600
            if path in self.chunks:
                return 300
            content = path.read_bytes()
            if content == b'header-only':
                raise KeyError('duration')
            if content == b'short':
                return 10
            return 600 if path == self.joined else 300

        def command(args):
            self.commands.append(args)
            if args[0] == 'demucs':
                destination = self.wavs[self.chunks.index(Path(args[-1]))]
                destination.write_bytes(b'short' if self.incomplete_generation else b'complete')
            else:
                self.joined.write_bytes(b'complete')

        for target, options in (
            ('core.demucs.get_duration', {'side_effect': duration}),
            ('core.demucs.run_cmd', {'side_effect': command}),
            ('core.demucs._split_audio', {'return_value': self.chunks}),
        ):
            patcher = patch(target, **options)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_header_only_cache_is_redone_and_complete_chunk_is_reused(self):
        self.wavs[1].write_bytes(b'header-only')
        result = extract_vocals_demucs(self.source)
        demucs = [cmd for cmd in self.commands if cmd[0] == 'demucs']
        self.assertEqual([Path(cmd[-1]) for cmd in demucs], [self.chunks[1]])
        self.assertEqual(result, self.joined)

    def test_incomplete_generated_wav_is_not_joined(self):
        self.wavs[1].write_bytes(b'header-only')
        self.incomplete_generation = True
        with self.assertRaisesRegex(ValueError, '未生成完整人声'):
            extract_vocals_demucs(self.source)
        self.assertFalse(any(cmd[0] == 'ffmpeg' for cmd in self.commands))

    def test_incomplete_joined_cache_is_rebuilt_without_reseparating(self):
        self.joined.write_bytes(b'short')
        extract_vocals_demucs(self.source)
        self.assertEqual([cmd[0] for cmd in self.commands], ['ffmpeg'])


if __name__ == '__main__':
    unittest.main()
