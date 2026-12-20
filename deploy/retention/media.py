"""Exercise the actual serving image's local-only audio tools on synthetic speech inputs."""

import base64
import io
import os
import secrets
import subprocess
import tempfile
import wave
from pathlib import Path

if not __debug__ or os.getenv('RETENTION_TEST') != 'synthetic':
    raise SystemExit('Requires a synthetic test container')

for tool in ('ffmpeg', 'ffprobe'):
    protocols = subprocess.check_output([tool, '-hide_banner', '-protocols'], text=True)
    enabled = {line.strip() for line in protocols.splitlines() if line.startswith('  ')}
    assert enabled == {'file', 'cache', 'pipe'}, protocols

with tempfile.TemporaryDirectory() as test:
    os.environ.update(
        DATA_DIR=test,
        STATIC_DIR=str(Path(test) / 'static'),
        DATABASE_URL='sqlite:///' + test + '/db',
        WEBUI_SECRET_KEY=secrets.token_hex(32),
        OFFLINE_MODE='true',
        HF_HUB_OFFLINE='1',
        OMP_NUM_THREADS='1',
    )
    import av
    import numpy as np
    from faster_whisper.audio import decode_audio
    from open_webui.retrieval.loaders.pdf import PDFLoader
    from open_webui.routers import audio
    from open_webui.utils.canvases import draw_canvas
    from PIL import Image

    rate = 48000
    tone = (8192 * np.sin(2 * np.pi * 440 * np.arange(2 * rate) / rate)).astype('<i2')
    for container, codec in [('webm', 'opus'), ('mp4', 'aac'), ('flac', 'flac')]:
        path = Path(test) / f'voice.{container}'
        with av.open(str(path), 'w') as output:
            stream = output.add_stream(codec, rate=rate)
            stream.layout = 'mono'
            if codec == 'opus':
                # Only this synthetic WebM fixture uses FFmpeg's native Opus encoder.
                stream.options = {'strict': 'experimental'}
            frame = av.AudioFrame.from_ndarray(tone[None], format='s16', layout='mono')
            frame.sample_rate = rate
            output.mux(stream.encode(frame))
            output.mux(stream.encode(None))
        # MP4 has its index at the end, so this also exercises cache:pipe:0.
        wav = audio.convert_audio_to_wav(path.read_bytes())
        with wave.open(io.BytesIO(wav)) as reader:
            assert (reader.getnchannels(), reader.getframerate()) == (1, 16000)
            assert 31000 < reader.getnframes() < 33000
        assert audio.is_audio_conversion_required(str(path)) == (container != 'flac')

    mp3 = Path(test) / 'voice.mp3'
    assert audio.transcode_audio_to_mp3(tone.tobytes(), 'audio/pcm;rate=48000;channels=1', str(mp3))
    samples = decode_audio(str(mp3))
    assert 31000 < len(samples) < 33000 and np.max(np.abs(samples)) > 0.1
    chunks = audio.split_audio(str(mp3), max_bytes=7000)
    assert len(chunks) >= 2 and all(0 < Path(chunk).stat().st_size <= 7000 for chunk in chunks)
    print('Local audio protocols, recording formats, TTS, Whisper decode and chunking passed.')

    node = {'type': 'text', 'x': 0, 'y': 0, 'width': 190, 'height': 50, 'text': 'Blue notebook', 'shape': 'none'}
    data = draw_canvas({'a': node}, {}, {}, {})
    assert data.startswith('data:image/png;base64,')
    pdf = Path(test) / 'drawing.pdf'
    with Image.open(io.BytesIO(base64.b64decode(data.split(',', 1)[1]))) as image:
        image.convert('RGB').save(pdf, 'PDF', quality=97)
    pages = list(PDFLoader(str(pdf), extract_images=True).lazy_load())
    assert len(pages) == 1 and 'notebook' in pages[0].page_content.lower()
    print('Offline canvas export and PDF image recognition passed.')
