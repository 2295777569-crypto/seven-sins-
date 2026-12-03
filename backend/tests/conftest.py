"""pytest 全局夹具。

必须在任何测试 import main/core 之前执行：把日志目录指到系统临时目录，
避免测试进程（import main 会触发 setup_logging）把转录/答案/错误日志
写进项目根目录 log/ 污染生产日志。
"""

import os
import sys
import tempfile
from types import SimpleNamespace

# 测试环境可能没有 PortAudio (sounddevice 未安装): 提供最小 stub 满足
# services/audio.py 的 import 与类注解求值。用真实导入探测, 存在时不污染。
try:
    import sounddevice  # noqa: F401
except ImportError:
    sys.modules["sounddevice"] = SimpleNamespace(
        InputStream=object,
        RawInputStream=object,
        OutputStream=object,
        WasapiSettings=object,
        query_devices=lambda *a, **k: [],
        query_hostapis=lambda *a, **k: [],
        default=SimpleNamespace(device=None),
    )

_TEST_LOG_DIR = os.path.join(tempfile.gettempdir(), "ia-test-logs")

import core.logger as _logger  # noqa: E402

_logger.LOG_DIR = _TEST_LOG_DIR
