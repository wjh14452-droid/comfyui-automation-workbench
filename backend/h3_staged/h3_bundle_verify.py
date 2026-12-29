"""Inspect H3 CPU torch-save data without torch, tensor allocation or arbitrary globals."""
from collections import OrderedDict
import io
import pickle
import zipfile

_STORAGE_BYTES = {'FloatStorage': 4, 'LongStorage': 8, 'HalfStorage': 2,
                  'BFloat16Storage': 2, 'DoubleStorage': 8, 'IntStorage': 4,
                  'ShortStorage': 2, 'CharStorage': 1, 'ByteStorage': 1, 'BoolStorage': 1}


class _Tensor:
    """Only the trusted rebuild callback can create this opaque descriptor."""
    def __init__(self, size):
        self.size = size

    def __setstate__(self, state):
        raise ValueError('H3 tensor descriptor BUILD state is forbidden')


class _Storage:
    def __init__(self, count):
        self.count = count

    def __setstate__(self, state):
        raise ValueError('H3 storage descriptor BUILD state is forbidden')


def verify_prepared_bundle(path, fingerprint):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        headers = [n for n in names if n.endswith('/data.pkl')]
        if len(headers) != 1 or len(names) != len(set(names)):
            raise ValueError('Invalid H3 bundle archive')
        header = headers[0]
        prefix = header[:-len('data.pkl')]
        if archive.getinfo(header).file_size > 4 * 1024 * 1024:
            raise ValueError('H3 bundle metadata too large')

        def tensor(storage, offset, size, stride, *extra):
            if (not isinstance(storage, _Storage)
                    or type(offset) is not int or offset < 0 or not isinstance(size, tuple)
                    or not isinstance(stride, tuple) or not size or len(size) != len(stride)
                    or any(type(v) is not int or v <= 0 for v in size)
                    or any(type(v) is not int or v < 0 for v in stride)):
                raise ValueError('Invalid H3 tensor shape/storage')
            extent = offset + sum((d - 1) * s for d, s in zip(size, stride))
            if extent >= storage.count:
                raise ValueError('H3 tensor exceeds storage')
            return _Tensor(size)

        class Reader(pickle.Unpickler):
            def find_class(self, module, name):
                if module == 'collections' and name == 'OrderedDict':
                    return OrderedDict
                if module == 'torch._utils' and name == '_rebuild_tensor_v2':
                    return tensor
                if module == 'torch' and name in _STORAGE_BYTES:
                    return ('storage_type', name)
                raise ValueError('Unsupported H3 bundle pickle global: ' + module + '.' + name)

            def persistent_load(self, key):
                if (not isinstance(key, tuple) or len(key) != 5 or key[0] != 'storage'
                        or not isinstance(key[1], tuple) or len(key[1]) != 2 or key[1][0] != 'storage_type'
                        or key[1][1] not in _STORAGE_BYTES
                        or key[3] != 'cpu' or type(key[4]) is not int or key[4] <= 0
                        or not isinstance(key[2], str) or not key[2].isdigit()):
                    raise ValueError('Invalid H3 CPU storage reference')
                item = archive.getinfo(prefix + 'data/' + key[2])
                if item.file_size != key[4] * _STORAGE_BYTES[key[1][1]]:
                    raise ValueError('Invalid H3 storage size')
                return _Storage(key[4])

        payload = Reader(io.BytesIO(archive.read(header))).load()
        if (not isinstance(payload, dict) or payload.get('schema') != 'manju-v2-h3-prepared-v1'
                or not isinstance(payload.get('metadata'), dict)
                or payload['metadata'].get('fingerprint') != fingerprint):
            raise ValueError('H3 prepared bundle schema/fingerprint mismatch')
        for key in ('positive', 'negative'):
            conditioning = payload.get(key)
            if (not isinstance(conditioning, list) or not conditioning
                    or any(not isinstance(item, (list, tuple)) or len(item) != 2
                           or not isinstance(item[0], _Tensor) or len(item[0].size) < 2
                           or not isinstance(item[1], dict) for item in conditioning)):
                raise ValueError('Invalid H3 conditioning')
        latent = payload.get('latent')
        samples = latent.get('samples') if isinstance(latent, dict) else None
        marker = '__manju_v2_nested_tensor__'
        if not isinstance(samples, dict) or set(samples) != {marker}:
            raise ValueError('Invalid H3 nested latent samples')
        tensors = samples[marker]
        if not isinstance(tensors, list) or len(tensors) != 2 or any(not isinstance(t, _Tensor) for t in tensors):
            raise ValueError('Invalid H3 latent tensors')
        video, audio = (t.size for t in tensors)
        if len(video) != 5 or video[1] != 24 or len(audio) != 4 or audio[1:3] != (32, 2) or video[0] != audio[0]:
            raise ValueError('Invalid H3 video/audio latent dimensions')
        if archive.testzip() is not None:
            raise ValueError('H3 prepared bundle CRC mismatch')
        return True
