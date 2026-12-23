"""Preflight for seekable NumPy scenes, based on the Starry Night render."""


def maps(x, y):
    """Prepare separate OpenCV remap coordinates without copying valid grids."""
    import numpy as np
    x, y = (np.ascontiguousarray(a, dtype=np.float32) for a in (x, y))
    if x.ndim != 2 or x.shape != y.shape or not x.size:
        raise ValueError('expected matching non-empty 2D coordinate grids')
    return x, y


def probe(render, count, width, height, peaks=()):
    """Check a few actual BGR frames before starting audio or FFmpeg."""
    import numpy as np
    if min(count, width, height) < 1 or width % 2 or height % 2:
        raise ValueError('need positive frame count and even positive dimensions')
    indices = sorted({0, count - 1, *(tuple(peaks) or (count // 2,))})
    if indices[0] < 0 or indices[-1] >= count:
        raise ValueError('peak outside timeline')
    for i in indices:
        try:
            frame = render(i)
            if (frame.shape != (height, width, 3) or frame.dtype != np.uint8
                    or not frame.flags.c_contiguous):
                raise ValueError('expected contiguous HxWx3 uint8')
            del frame
        except Exception as exc:
            raise ValueError(f'frame {i}: {exc}') from exc
    return indices
