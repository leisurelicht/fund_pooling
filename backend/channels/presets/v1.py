"""首版预置渠道，按初始写入顺序冻结。调整目录时请新增版本和数据迁移。"""

from typing import Final

PRESETS: Final[tuple[tuple[str, str], ...]] = (
    ("支付宝", "third_party"),
    ("天天基金", "third_party"),
    ("腾讯理财通", "third_party"),
    ("京东金融", "third_party"),
    ("招商银行", "bank"),
    ("中国工商银行", "bank"),
    ("中国建设银行", "bank"),
    ("中国银行", "bank"),
    ("中信证券", "broker"),
    ("华泰证券", "broker"),
    ("东方财富证券", "broker"),
    ("国泰海通证券", "broker"),
    ("南方基金", "direct"),
    ("万家基金", "direct"),
    ("大成基金", "direct"),
    ("易方达基金", "direct"),
)
