"""把官方的百分比分給那段時間的每一次呼叫。純計算。

官方決定總共用了多少，這裡的紀錄決定是誰用的。所以同一個窗口裡，所有呼叫分到的加上「別處」，就等於官方的數字。
用過去的比例去推會不準：各種 token 在官方那邊怎麼計算沒有公開，同樣的用量，這一週和上一週占的百分比可以差兩成以上。"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

STEP = 3  # 官方大多只給整數，累積到 3% 才分一次，四捨五入的誤差才不會太大
TOO_LITTLE = 0.5  # 1% 的用量不到平常的一半，多出來的不可能是這裡用的


@dataclass
class Split:
    shares: list[float | None]  # 每一次呼叫占上限的百分比。None：還沒有任何官方數字可以比
    elsewhere: list[tuple[float, float]] = field(default_factory=list)  # （時間, 百分比）：這裡的紀錄說明不了的


def split(times: list[float], costs: list[float], readings: list[tuple[float, float]], start: float,
          usual: float | None = None, may_drop: bool = False) -> Split:
    """一個窗口。times、costs 是每次呼叫的時間與用量，由舊到新；readings 是（時間, 官方百分比），由舊到新。

    usual：平常 1% 大約是多少用量，用來認出別處的用量，和估最後一次官方數字之後的。may_drop：這期間官方可能重設過。"""
    result = Split([None] * len(times))
    sums = [0.0]
    for cost in costs:
        sums.append(sums[-1] + cost)
    spent = given = 0.0  # 分好的那幾段：用量與百分比

    def give(since: int, until: int, percent: float) -> None:
        total = sums[until] - sums[since]
        for i in range(since, until):
            result.shares[i] = percent * costs[i] / total if total else 0.0

    def settle(since: int, moment: float, percent: float, rough: bool) -> int:
        """把這一段分掉，回傳下一段從哪一次呼叫開始。rough：最後不到 STEP 的一段，誤差大，不能拿來當比例。"""
        nonlocal spent, given
        until = bisect.bisect_right(times, moment)
        total = sums[until] - sums[since]
        if not total:
            if percent:
                result.elsewhere.append((moment, percent))
            give(since, until, 0.0)
            return until
        mine = percent
        if rough:  # 官方顯示 2 時，實際是 2 到 3 之間
            rate = spent / given if given else usual
            if not rate and not percent:
                return since  # 官方還是 0，又沒有比例可以估
            mine = min(max(total / rate, percent), percent + 1) if rate else percent
        elif usual:
            mine = min(percent, total / (usual * TOO_LITTLE))
            if percent - mine < 1:
                mine = percent
            else:
                result.elsewhere.append((moment, percent - mine))
        if not rough:
            spent, given = spent + total, given + mine
        give(since, until, mine)
        return until

    first, base, last = 0, 0.0, (start, 0.0)
    for moment, percent in readings:
        if percent < last[1]:
            if may_drop and last[1] - percent >= STEP:  # 用掉了官方送的重設
                if last[1] > base:
                    first = settle(first, last[0], last[1] - base, rough=True)
                base, last = percent, (moment, percent)
            continue  # 閒置的對話報的舊數字
        last = (moment, percent)
        if percent - base >= STEP:
            first, base = settle(first, moment, percent - base, rough=False), percent
    if last[1] > base or (readings and first < bisect.bisect_right(times, last[0])):
        first = settle(first, last[0], last[1] - base, rough=True)
    rate = spent / given if given else usual
    if rate is None and readings and last[1]:  # 第一次用，只有一兩個百分點可以比
        rate = sums[first] / last[1] if sums[first] else None
    if rate:
        for i in range(first, len(times)):
            result.shares[i] = costs[i] / rate
    return result
