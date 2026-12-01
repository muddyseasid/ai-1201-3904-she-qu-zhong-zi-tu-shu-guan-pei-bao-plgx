from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class ItemAssessment:
    multiplier: float = 1.0
    details: Mapping | None = None
    denial: str = ''
    # Soil-readiness tier carried into basket ordering (lower ranks first).
    tier: int = 9

    @classmethod
    def refuse(cls, reason):
        return cls(0, None, reason)


#: 有当日/窗口内地温实测且热量目标达标。
SOIL_VERIFIED = 0
#: 有地温实测，但覆盖不足或热量未达目标。
SOIL_MEASURED_PARTIAL = 1
#: 种袋完全没有地温监测记录（缺测）。
SOIL_UNVERIFIED = 2
