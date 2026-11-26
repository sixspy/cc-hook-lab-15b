"""指纹去重服务的命名别名。

主实现放在 :mod:`app.services.指纹`；题目文字称其为“指纹去重”，
因此保留同名模块，方便不同测试/页面按语境导入。
"""
from app.services.指纹 import *  # noqa: F401,F403
from app.services.指纹 import (  # noqa: F401
    算法版本,
    默认去重窗秒,
    骨签,
    计算指纹,
    解析时刻,
    格式化时刻,
    加秒,
    剩余秒,
    去重窗秒,
    预览,
)
