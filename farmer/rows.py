"""Row serializers: game state -> BSATN rows exactly as the client's table definitions expect them."""
import json
import os
import struct

from .data import OFFLINE_DIR
from .wire import pstr

def make_tile(tile_id, owner_id_hex, r, c, crop_id=0, field_state=1, object_id=1, object_type=0, finish_time=0, size_row=1, size_col=1, fertilizer_state=0, has_magic_dust=False, rotation=0, expansion_level=0):
    if isinstance(owner_id_hex, (bytes, bytearray)) and len(owner_id_hex) == 32:
        id_bytes = bytes(owner_id_hex)
    else:
        clean_id = (str(owner_id_hex)[2:] if str(owner_id_hex).startswith('0x') else str(owner_id_hex)).lower().ljust(64, '0')[:64]
        id_bytes = bytes.fromhex(clean_id)[::-1]
    b = bytearray()
    b.extend(struct.pack('<Q', tile_id))           # 0: id (8)
    b.extend(id_bytes)                             # 1: owner_id (32)
    b.extend(struct.pack('<H', r))                 # 2: row (2)
    b.extend(struct.pack('<H', c))                 # 3: col (2)
    b.extend(struct.pack('<H', object_id))         # 4: object_id (2)
    b.extend(struct.pack('<B', object_type))       # 5: object_type (1)
    b.extend(struct.pack('<B', int(rotation) & 0xFF)) # 6: rotation (1)
    b.extend(struct.pack('<Q', finish_time))       # 7: finish_time (8)
    b.extend(struct.pack('<B', int(fertilizer_state))) # 8: fertilizer_state (1)
    b.extend(struct.pack('<H', crop_id))           # 9: crop_id (2)
    b.extend(struct.pack('<B', field_state))       # 10: field_state (1, 1=plowed, 2=seeded)
    b.extend(struct.pack('<B', int(expansion_level)))  # 11: expansion_level (1)
    b.extend(struct.pack('<?', bool(has_magic_dust))) # 12: has_magic_dust (1)
    b.extend(struct.pack('<I', 0))                 # 13: additional_data (4)
    b.extend(struct.pack('<B', size_row))          # 14: size_row (1)
    b.extend(struct.pack('<B', size_col))          # 15: size_col (1)
    return bytes(b)

def make_achievement_row(ach_id, ident_bytes, achievement_type_id, count, level=0, distinct_ids=None):
    if distinct_ids is None:
        distinct_ids = []
    json_str = json.dumps(distinct_ids, separators=(',', ':'))
    b_str = json_str.encode('ascii')
    b = bytearray()
    b.extend(struct.pack('<Q', int(ach_id)))              # 0: id (8)
    b.extend(ident_bytes)                                # 1: identity (32)
    b.extend(struct.pack('<H', int(achievement_type_id))) # 2: achievementId (2)
    b.extend(struct.pack('<i', int(count)))              # 3: count (4)
    b.extend(struct.pack('<I', len(b_str)) + b_str)      # 4: distinctIds (4 + len)
    b.extend(struct.pack('<B', int(level)))              # 5: level (1)
    return bytes(b)

def make_background_row(bg_id, ident_bytes):
    b = bytearray()
    b.extend(struct.pack('<Q', int(bg_id) + 1))          # 0: id (8)
    b.extend(ident_bytes)                                # 1: identity (32)
    b.extend(struct.pack('<B', int(bg_id)))              # 2: backgroundId (1)
    return bytes(b)

def make_quest_slot_row(quest_id, ident_bytes, slot, template_id, progress, goal, rarity, reward_type_tag, reward_amount, cooldown_until=0, expires_at=0):
    b = bytearray()
    b.extend(struct.pack('<Q', int(quest_id)))           # 0: id (8)
    b.extend(ident_bytes)                               # 1: identity (32)
    b.extend(struct.pack('<B', int(slot)))               # 2: slot (1)
    b.extend(struct.pack('<H', int(template_id)))        # 3: questTemplateId (2)
    b.extend(struct.pack('<i', int(progress)))           # 4: progress (4)
    b.extend(struct.pack('<I', 2) + b'[]')               # 5: progressIds: "[]" (6)
    b.extend(struct.pack('<i', int(goal)))               # 6: goal (4)
    b.extend(struct.pack('<B', int(rarity)))             # 7: rarity (1)
    b.extend(struct.pack('<B', int(reward_type_tag)))    # 8: rewardType (1)
    b.extend(struct.pack('<i', int(reward_amount)))      # 9: rewardAmount (4)
    b.extend(struct.pack('<Q', int(cooldown_until)))     # 10: cooldownUntil (8)
    b.extend(struct.pack('<Q', int(expires_at)))         # 11: expiresAt (8)
    return bytes(b)

def make_player_settings_row(ident_bytes, user_save):
    st = user_save.get('user_settings')
    if not isinstance(st, dict):
        st = {}

    prefix = st.get('prefix', '')
    badge_name = st.get('badge_name', '')
    ignore_list = st.get('ignore_list', '')
    join_msg = st.get('join_msg_visible', True)
    block_fr = st.get('block_friend_requests', False)
    block_rank = st.get('block_ranking_visit', False)
    sound_enabled = st.get('sound_enabled', True)
    music_enabled = st.get('music_enabled', True)
    free_skin = st.get('free_skin_change', False)
    tree_trans = st.get('tree_transparent', False)
    bld_trans = st.get('building_transparent', False)
    dec_trans = st.get('decoration_transparent', False)
    anim_off = st.get('animation_off', False)
    bg_id = user_save.get('background_id', 0)
    last_chat = st.get('last_chat_time', 0)
    last_whisper = st.get('last_whisper_from', '')
    sound_vol = float(st.get('sound_volume', 1.0))
    music_vol = float(st.get('music_volume', 1.0))
    last_report = st.get('last_report_time', 0)
    work_tools = st.get('work_tools_default', 0)
    chat_trans = st.get('chat_translation', False)

    b = bytearray()
    b.extend(ident_bytes)                                                # 0: identity (32B)
    b.extend(struct.pack('<I', len(prefix)) + prefix.encode('utf-8'))    # 1: prefix
    b.extend(struct.pack('<I', len(badge_name)) + badge_name.encode('utf-8')) # 2: badgeName
    b.extend(struct.pack('<I', len(ignore_list)) + ignore_list.encode('utf-8')) # 3: ignoreList
    b.append(1 if join_msg else 0)                                      # 4: joinMsgVisible
    b.append(1 if block_fr else 0)                                      # 5: blockFriendRequests
    b.append(1 if block_rank else 0)                                    # 6: blockRankingVisit
    b.append(1 if sound_enabled else 0)                                  # 7: soundEnabled
    b.append(1 if music_enabled else 0)                                  # 8: musicEnabled
    b.append(1 if free_skin else 0)                                      # 9: freeSkinChange
    b.append(1 if tree_trans else 0)                                     # 10: treeTransparent
    b.append(1 if bld_trans else 0)                                      # 11: buildingTransparent
    b.append(1 if dec_trans else 0)                                      # 12: decorationTransparent
    b.append(1 if anim_off else 0)                                       # 13: animationOff
    b.append(int(bg_id) & 0xFF)                                          # 14: background
    b.extend(struct.pack('<Q', int(last_chat)))                          # 15: lastChatTime
    b.extend(struct.pack('<I', len(last_whisper)) + last_whisper.encode('utf-8')) # 16: lastWhisperFrom
    b.extend(struct.pack('<f', sound_vol))                               # 17: soundVolume
    b.extend(struct.pack('<f', music_vol))                               # 18: musicVolume
    b.extend(struct.pack('<Q', int(last_report)))                        # 19: lastReportTime
    b.append(int(work_tools) & 0xFF)                                     # 20: workToolsDefault
    b.append(1 if chat_trans else 0)                                     # 21: chatTranslation
    return bytes(b)

def machine_flags(save):
    ids = {t.get('object_id') for t in save.get('farm_tiles', [])}
    return {"tractor": 5000 in ids, "harvester": 5001 in ids, "seeder": 5002 in ids, "fertilizer": 5003 in ids,
            "tanker": 5004 in ids, "silo": 3300 in ids}


def make_resources_row(ident_bytes, spin_tickets=0, money_spin_tickets=0, pass_xp=0, user_save=None):
    res_path = os.path.join(OFFLINE_DIR, "resources_template_row.bin")
    if os.path.exists(res_path):
        with open(res_path, 'rb') as f:
            res = bytearray(f.read())
    else:
        res = bytearray(147)
    res[:32] = ident_bytes
    if user_save is not None:
        struct.pack_into('<i', res, 32, int(user_save.get('fuel', 1000)))
        struct.pack_into('<i', res, 36, int(user_save.get('refresher', 0)))
        struct.pack_into('<i', res, 40, int(user_save.get('fertilizer', 0)))
        struct.pack_into('<i', res, 44, int(user_save.get('premium_fertilizer', 0)))
        struct.pack_into('<i', res, 48, int(user_save.get('feed', 0)))
        struct.pack_into('<i', res, 52, int(user_save.get('premium_feed', 0)))
        struct.pack_into('<i', res, 56, int(user_save.get('magic_dust', 0)))
        struct.pack_into('<i', res, 60, int(user_save.get('job_energy', 1500)))
        struct.pack_into('<i', res, 64, int(user_save.get('wf_trees', 0)))
        struct.pack_into('<i', res, 68, int(user_save.get('wf_animals', 0)))
        struct.pack_into('<i', res, 72, int(user_save.get('spin_tickets', 0)))
        struct.pack_into('<i', res, 76, int(user_save.get('pass_xp', 0)))
        res[80] = 1 if user_save.get('has_premium_pass') else 0
        res[130] = int(user_save.get('pass_discount', 0)) & 0xFF
        flags = machine_flags(user_save)
        for offset, name in enumerate(("tractor", "harvester", "seeder", "fertilizer", "tanker", "silo")):
            res[93 + offset] = 1 if flags[name] else 0
        struct.pack_into('<Q', res, 114, int(user_save.get('regen_anchor_ms', 0)))
        struct.pack_into('<I', res, 135, int(user_save.get('passive_day', 0)))
        struct.pack_into('<II', res, 139, int(user_save.get('passive_job_energy_today', 0)), int(user_save.get('passive_fuel_today', 0)))
        # Daily-login state: the client decides whether to offer the reward from lastLoginDate,
        # so it must reflect what the server has actually granted. The date is always 10 chars
        # (YYYY-MM-DD), which keeps this row fixed-size (147).
        struct.pack_into('<I', res, 81, int(user_save.get('login_streak', 0)))
        res[104:114] = str(user_save.get('last_login_date') or '1970-01-01')[:10].ljust(10).encode('ascii', 'replace')
        struct.pack_into('<i', res, 131, int(user_save.get('money_spin_tickets', 0)))
    else:
        struct.pack_into('<i', res, 72, int(spin_tickets))
        struct.pack_into('<i', res, 76, int(pass_xp))
        struct.pack_into('<i', res, 131, int(money_spin_tickets))
    return bytes(res)

def make_wallet_row(ident_bytes, money, gold, xp):
    return ident_bytes + struct.pack('<qqq', int(money), int(gold), int(xp))

def make_spin_result_row(spin_id, ident_bytes, batch_id, reward_type, wheel_type, reward_data=0):
    b = bytearray()
    b.extend(struct.pack('<Q', int(spin_id)))       # 0: id (8)
    b.extend(ident_bytes)                          # 1: identity (32)
    b_batch = (batch_id or "").encode('utf-8')
    b.extend(struct.pack('<I', len(b_batch)) + b_batch) # 2: batchId string (4 + len)
    b.extend(struct.pack('<B', int(reward_type)))  # 3: reward (1)
    b.extend(struct.pack('<B', int(wheel_type)))   # 4: wheelType (1)
    b.extend(struct.pack('<i', int(reward_data)))  # 5: rewardData (4)
    return bytes(b)


# ---------------------------------------------------------------- location / presence enums (upstream order)
LOC_OWN_FARM, LOC_MARKETPLACE, LOC_VISIT_FARM, LOC_VILLAGE = 0, 1, 2, 3
JOB_OWNER, JOB_VISITOR, JOB_PLOW, JOB_HARVEST = 0, 1, 2, 3
CHAT_FARM, CHAT_GLOBAL, CHAT_WHISPER, CHAT_MARKETPLACE, CHAT_VILLAGE = 0, 1, 2, 3, 4
OBJECT_TYPE_TAGS = ["field", "tree", "animal", "building", "decoration", "machine"]


def tile_row(t, ident):
    """Serialize a farm tile dict. Pure function of the dict: the same tile always gives the same bytes."""
    return make_tile(
        t['id'], ident, t['r'], t['c'],
        crop_id=t.get('crop_id', 0), field_state=t.get('field_state', 1),
        object_id=t.get('object_id', 1), object_type=t.get('object_type', 0),
        finish_time=int(t.get('finish_time') or 0),
        size_row=t.get('size_row', 1), size_col=t.get('size_col', 1),
        fertilizer_state=t.get('fertilizer_state', 0), has_magic_dust=t.get('has_magic_dust', False),
        rotation=t.get('rotation', 0), expansion_level=t.get('expansion_level', 0))


def player_row(ident, save, online, friend_count=0):
    b = bytearray()
    b.extend(ident)
    b.extend(struct.pack('<Q', int(save['player_id'])))
    b.extend(pstr(save.get('username', 'Farmer')))
    b.extend(struct.pack('<qqq', int(save.get('money', 0)), int(save.get('gold', 0)), int(save.get('xp', 0))))
    b.extend(struct.pack('<I', int(save.get('level', 1))))
    b.append(1 if online else 0)
    b.append(int(save.get('rank', 0)) & 0xFF)
    b.append(int(save.get('farm_size', 32)) & 0xFF)
    b.append(int(save.get('background_id', 0)) & 0xFF)
    b.append(1 if save.get('has_bought_gold') else 0)
    b.append(1 if save.get('status_visible', True) else 0)
    b.extend(struct.pack('<I', friend_count))
    b.extend(struct.pack('<ii', int(save.get('gifts_sent', 0)), int(save.get('gifts_received', 0))))   # giftsSent, giftsReceived
    b.append(int(save.get('language', 0)) & 0xFF)
    b.extend(struct.pack('<QQ', int(save.get('last_seen_us', 0)), int(save.get('created_us', 0))))
    b.append(1)                                              # tutorialDone
    return bytes(b)


DEFAULT_CHARACTER = [0, 0, 0xd0, 0x07, 0, 0xb8, 0x0b, 0, 0xa0, 0x0f, 0, 0x88, 0x13, 0, 0x70, 0x17, 0, 0x58, 0x1b, 0]


def character_row(ident, save):
    ch = save.get('character')
    if not ch or len(ch) != 20:
        ch = DEFAULT_CHARACTER
    return bytes(ident) + bytes(ch)


def presence_row(ident, save, p):
    """player_presence row. p is the session's presence dict; the nickname makes the row variable length."""
    b = bytearray()
    b.extend(ident)
    b.append(p['location'])
    b.extend(p['farm_owner'])
    b.extend(pstr(save.get('username', 'Farmer')))
    b.extend(struct.pack('<HHHH', p['row'], p['col'], p['target_row'], p['target_col']))
    b.extend(struct.pack('<QQQ', p['last_move_at'], p['last_action_at'], p['arrival_at']))
    b.append(p['job'])
    b.append(1 if p['tab_focused'] else 0)
    b.append(p.get('machine_type', 0))                       # machineType (0 = none, else action ordinal + 1)
    b.extend(struct.pack('<HH', p.get('machine_row', 0), p.get('machine_col', 0)))
    b.extend(struct.pack('<Q', p['last_activity_at']))
    b.append(1 if p['location'] == LOC_MARKETPLACE else 0)   # atMarketplace
    b.append(p.get('work_tools', 0))                         # workTools: 0 mixed, 1 hand, 2 machine
    b.append(1 if p['location'] == LOC_VILLAGE else 0)       # atVillage
    return bytes(b)


def global_config_row(active_season=0, active_event=0):
    b = bytearray()
    b.append(0)
    b.append(int(active_season) & 0xFF)
    b.append(int(active_event) & 0xFF)
    b.append(0)
    b.extend(bytes([128, 230, 224, 223, 18, 96, 6, 0, 232, 3, 0, 0, 44, 1, 0, 0]))
    return bytes(b)


def warehouse_capacity_row(ident, max_slots):
    return bytes(ident) + struct.pack('<H', int(max_slots))


def warehouse_item_row(ident, item):
    return (struct.pack('<Q', int(item['id'])) + bytes(ident) + struct.pack('<H', int(item['object_id']))
            + struct.pack('<B', int(item['object_type'])) + pstr(item.get('name', '')))


def special_crop_row(ident, crop_id, amount):
    return struct.pack('<Q', int(crop_id)) + bytes(ident) + struct.pack('<Hi', int(crop_id), int(amount))


def battle_pass_claim_row(ident, pass_level):
    return struct.pack('<Q', 10 ** 12 + pass_level) + bytes(ident) + struct.pack('<B', pass_level)


def friend_link_row(link):
    return struct.pack('<QQQB', int(link['id']), int(link['a']), int(link['b']), int(link['status']))


def public_chat_row(m):
    return (struct.pack('<Q', int(m['id'])) + bytes(m['sender']) + pstr(m['sender_name']) + struct.pack('<B', m.get('rank', 0))
            + pstr('') + pstr(m.get('badge', '')) + struct.pack('<B', m['chat_type']) + bytes(m['farm_owner'])
            + pstr(m['text']) + struct.pack('<q', int(m['sent_us'])) + pstr(m.get('farm_name', '')))


def whisper_row(m):
    return (struct.pack('<Q', int(m['id'])) + bytes(m['sender']) + pstr(m['sender_name']) + struct.pack('<B', m.get('rank', 0))
            + pstr('') + pstr(m.get('badge', '')) + bytes(m['recipient']) + pstr(m['recipient_name'])
            + pstr(m['text']) + struct.pack('<q', int(m['sent_us'])))


def stall_animal_row(ident, a):
    return (struct.pack('<QQ', int(a['id']), int(a['stall_tile_id'])) + bytes(ident)
            + struct.pack('<HBQBBB', int(a['animal_id']), int(a.get('rotation', 0)), int(a['finish_time']),
                          int(a.get('feed_state', 0)), 1 if a.get('has_magic_dust') else 0, int(a.get('slot_index', 0))))


def job_invitation_row(i):
    return struct.pack('<QQQBqB', int(i['id']), int(i['inviter']), int(i['worker']), int(i['job_type']), int(i['created_us']), int(i['work_tools']))


def job_response_row(r):
    return struct.pack('<QQQBBq', int(r['id']), int(r['inviter']), int(r['worker']), int(r['job_type']), 1 if r['accepted'] else 0, int(r['created_us']))


def starter_goal_row(ident, g):
    return bytes(ident) + struct.pack('<HIQQB', int(g['goal_id']), int(g['progress']), int(g['started_ms']), int(g['began_ms']),
                                      1 if g.get('return_gift_claimed') else 0)
