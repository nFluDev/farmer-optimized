"""Achievements: counters, level rungs and the money / XP / magic dust they pay out (upstream trackAchievement)."""
from . import data

# AchievementId (upstream)
MONEY_EARNED, MONEY_SPENT, BUY_BUILDING, BUY_DECORATION, BUY_ANIMAL, ALL_SEEDS_HARVESTED = 0, 1, 2, 3, 4, 5
HARVEST_FRUIT, HARVEST_VEGETABLE, HARVEST_GRAIN, HARVEST_FLOWER, HARVEST_TREE, HARVEST_ANIMAL = 6, 7, 8, 9, 10, 11
FRIEND_COUNT = 31
FERTILIZE_TIME, FERTILIZE_MAGIC_DUST = 20, 21
HARVEST_DIFFERENT_GRAIN, HARVEST_DIFFERENT_FRUIT, HARVEST_DIFFERENT_FLOWER, HARVEST_DIFFERENT_VEGETABLE = 22, 23, 24, 25
HARVEST_DIFFERENT_TREE, HARVEST_DIFFERENT_ANIMAL, MASTER_COLLECTOR, ACHIEVEMENT_HUNTER = 26, 27, 28, 29
BUY_TREE, HARVEST_PREMIUM_SEED, HARVEST_DIFFERENT_PREMIUM_SEED = 32, 33, 34
PLOW_JOB, PLOW_JOB_ON_YOUR_FARM, HARVEST_JOB, HARVEST_JOB_ON_YOUR_FARM, NEIGHBOUR_HELP = 35, 36, 37, 38, 14

RUNG_REWARD = [(2_000, 1_000, 30), (5_000, 2_500, 60), (15_000, 6_000, 90), (40_000, 15_000, 120), (80_000, 30_000, 150),
               (150_000, 50_000, 180), (250_000, 75_000, 210), (400_000, 100_000, 240), (600_000, 150_000, 270),
               (1_000_000, 200_000, 300)]
REWARD_PERCENT = {BUY_BUILDING: 50, BUY_DECORATION: 50, 12: 50, 13: 50, 14: 50, FRIEND_COUNT: 50,
                  HARVEST_DIFFERENT_GRAIN: 25, HARVEST_DIFFERENT_FRUIT: 25, HARVEST_DIFFERENT_FLOWER: 25,
                  HARVEST_DIFFERENT_VEGETABLE: 25, HARVEST_DIFFERENT_TREE: 25, HARVEST_DIFFERENT_ANIMAL: 25,
                  MASTER_COLLECTOR: 25, HARVEST_DIFFERENT_PREMIUM_SEED: 25}
REWARD_MAX_LEVELS = 2

# CropCategory -> (count achievement, distinct achievement)
CROP_CATEGORY_ACH = {0: (HARVEST_FRUIT, HARVEST_DIFFERENT_FRUIT), 1: (HARVEST_VEGETABLE, HARVEST_DIFFERENT_VEGETABLE),
                     2: (HARVEST_GRAIN, HARVEST_DIFFERENT_GRAIN), 3: (HARVEST_FLOWER, HARVEST_DIFFERENT_FLOWER)}


def rung_payout(ach_id, rung):
    money, xp, dust = RUNG_REWARD[min(rung, len(RUNG_REWARD)) - 1]
    pct = REWARD_PERCENT.get(ach_id, 100)
    return money * pct // 100, xp * pct // 100, dust


STARTER_BY_ACHIEVEMENT = {ALL_SEEDS_HARVESTED: 'harvestField', HARVEST_TREE: 'harvestTree', HARVEST_ANIMAL: 'harvestAnimal', FERTILIZE_TIME: 'fertilize'}


def track(save, ach_id, value=1, item_id=None, starter=True):
    """Update one achievement and pay out any rungs reached. Returns the number of levels gained."""
    cfg = data.ACHIEVEMENTS_BY_ID.get(ach_id)
    if not cfg or not cfg['thresholds']:
        return 0
    entry = save.setdefault('achievements', {}).setdefault(str(ach_id), {"count": 0, "level": 0, "distinct_ids": []})
    new_distinct = False
    if cfg['distinct']:
        if item_id is None:
            return 0
        ids = entry.setdefault('distinct_ids', [])
        if item_id not in ids:
            ids.append(int(item_id))
            ids.sort()
            new_distinct = True
        count = len(ids)
    else:
        count = entry['count'] + int(value)
    old_level = entry['level']
    level = old_level
    money = xp = dust = 0
    while level < len(cfg['thresholds']) and count >= cfg['thresholds'][level]:
        level += 1
        m, x, d = rung_payout(ach_id, level)
        money, xp, dust = money + m, xp + x, dust + d
    entry['count'], entry['level'] = count, level
    if starter and ach_id in STARTER_BY_ACHIEVEMENT:
        data.starter_track(save, STARTER_BY_ACHIEVEMENT[ach_id], value)
    if level > old_level:
        save['money'] = save.get('money', 0) + money
        cap = data.xp_for_level(data.level_from_xp(save.get('xp', 0)) + REWARD_MAX_LEVELS) - save.get('xp', 0)
        data.add_xp_and_level(save, max(0, min(xp, cap)))
        save['magic_dust'] = save.get('magic_dust', 0) + dust
    gained = level - old_level
    if new_distinct and ach_id != MASTER_COLLECTOR:
        track(save, MASTER_COLLECTOR, 1, item_id)
    if gained > 0:
        track(save, ACHIEVEMENT_HUNTER, gained)
    return gained
