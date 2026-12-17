"""Validate a small, independent browser fragment and make it seekable."""
import io
from statistics import median

MAX_BYTES = 100 * 1024
SEGMENT_MS = 5000


def validate_clip(body):
    # Gunicorn runs one eventlet worker. Decode outside its event loop so
    # concurrent uploads do not block access checks or answer submissions.
    from eventlet import patcher, tpool
    if patcher.is_monkey_patched('thread'):
        return tpool.execute(_validate_clip, body)
    return _validate_clip(body)


def _validate_clip(body):
    import av
    if not body.startswith(b'\x1aE\xdf\xa3') or len(body) > MAX_BYTES:
        raise ValueError('Invalid WebM')
    output = io.BytesIO()
    try:
        with av.open(io.BytesIO(body), format='webm', options={'max_pixels': '1440000'}) as source:
            if len(source.streams) != 1 or len(source.streams.video) != 1:
                raise ValueError('Expected exactly one video track')
            stream = source.streams.video[0]
            codec = stream.codec_context
            width, height = codec.width, codec.height
            if (codec.name != 'vp9' or not 100 <= width <= 1600 or not 100 <= height <= 900):
                raise ValueError('Unexpected video format')
            codec.thread_count = 1
            codec.options = {'max_pixels': '1440000'}
            packets, stamps = [], []
            for packet in source.demux(stream):
                if packet.size == 0:
                    continue
                if len(packets) >= 13 or packet.pts is None or (not packets and not packet.is_keyframe):
                    raise ValueError('Invalid video packet')
                t = round(packet.pts * packet.time_base * 1000)
                if t < 0 or t > 6000 or (not stamps and t > 250) or (stamps and t <= stamps[-1]):
                    raise ValueError('Invalid timestamps')
                decoded = packet.decode()
                if len(decoded) != 1 or (decoded[0].width, decoded[0].height) != (width, height):
                    raise ValueError('Invalid VP9 frame')
                packets.append(packet)
                stamps.append(t)
            if not stamps:
                raise ValueError('Empty video')
            intervals = [b-a for a, b in zip(stamps, stamps[1:])]
            last_ms = 1000 if intervals and median(intervals) >= 750 else 500
            duration = stamps[-1] - stamps[0] + last_ms
            if duration > 6500:
                raise ValueError('Fragment too long')
            # MediaRecorder writes a live stream without a duration or seek index.
            # Repackage only validated video packets without re-encoding.
            with av.open(output, mode='w', format='webm') as dest:
                target = dest.add_stream_from_template(stream)
                for packet, stamp, length in zip(packets, stamps, intervals + [last_ms]):
                    packet.pts = packet.dts = round((stamp-stamps[0]) / (1000*packet.time_base))
                    packet.duration = round(length / (1000*packet.time_base))
                    packet.stream = target
                    dest.mux(packet)
        return output.getvalue(), duration
    except (av.error.FFmpegError, OverflowError, ZeroDivisionError) as error:
        raise ValueError('Invalid video') from error
