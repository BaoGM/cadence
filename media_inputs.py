# SPDX-License-Identifier: GPL-3.0-only
LOCAL_PROTOCOLS = 'file'


def open_local_media(source, **kwargs):
    import av
    return av.open(source, options={'protocol_whitelist': LOCAL_PROTOCOLS}, **kwargs)


def local_input_args(args):
    result = []
    for arg in args:
        if arg == '-i':
            # The pinned CLI predates tag n9.0.3. Disable slice threading on
            # input (CVE-2026-145314) without changing the encoder's threading.
            result.extend(('-thread_type:v', 'frame'))
            result.extend(('-protocol_whitelist', LOCAL_PROTOCOLS))
        result.append(arg)
    return result
