import argparse
import csv
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from xml.etree.ElementTree import parse

DATA_DIR = Path('data')
CSV_PATH = Path('맵별 경험치 효율.csv')

SPAWN_TICK = 7.5  # 실전 비교용 평균 주기(초). 시간당 480젠 가정
MAX_MOB_CAPACITY = 40


def load_mob():
    mob_dict = {}
    linked_mobs = defaultdict(list)
    for path in (DATA_DIR / 'Mob').rglob('*.xml'):
        tree = parse(path)
        root = tree.getroot()

        # 해당 몬스터 아이디 구하기
        mob_id = int(root.attrib['name'].split('.')[0])

        # 경험치, 레벨, 비행 여부 구하기
        exp_node = root.find('./dir[@name="info"]/int32[@name="exp"]')
        level_node = root.find('./dir[@name="info"]/int32[@name="level"]')
        link_node = root.find('./dir[@name="info"]/string[@name="link"]')
        if link_node is not None:
            linked_mobs[int(link_node.attrib['value'])].append(mob_id)

        mob_dict[mob_id] = {
            'exp': int(exp_node.attrib['value']) if exp_node is not None else 0,
            'level': int(level_node.attrib['value']) if level_node is not None else None,
            'flying': (root.find('./dir[@name="info"]/int32[@name="flySpeed"]') is not None
                       or root.find('./dir[@name="fly"]') is not None),
        }

    # 파일을 읽은 순서와 관계없이 비행 동작을 공유하는 몬스터까지 반영한다.
    flying = [mob_id for mob_id, mob in mob_dict.items() if mob['flying']]
    while flying:
        source = flying.pop()
        for mob_id in linked_mobs.pop(source, ()):
            mob_dict[mob_id]['flying'] = True
            flying.append(mob_id)

    return mob_dict


def load_map_name():
    map_name_dict = defaultdict(dict)
    tree = parse(DATA_DIR / 'String/Map.img.xml')
    root = tree.getroot()

    for node in root.findall('./dir/dir'):
        map_id = int(node.attrib['name'])
        street_name_node = node.find('./string[@name="streetName"]')
        map_name_node = node.find('./string[@name="mapName"]')

        map_name_dict[map_id]['streetName'] = street_name_node.attrib['value'] if street_name_node is not None else ''
        map_name_dict[map_id]['mapName'] = map_name_node.attrib['value'] if map_name_node is not None else ''

    return map_name_dict


# info 노드에서 정수 값 구하기 (없으면 기본값)
def find_info_int(root, name, default=0):
    node = root.find(f'./dir[@name="info"]/int32[@name="{name}"]')
    return int(node.attrib['value']) if node is not None else default


def calc_foothold_size(root):
    """수용량 계산에 쓰는 발판 경계 크기 (BMS CFieldMan::RestoreFoothold 재현)."""
    mbr_left = float('inf')
    mbr_top = float('inf')
    mbr_right = float('-inf')
    mbr_bottom = float('-inf')

    for fh in root.findall('./dir[@name="foothold"]//int32[@name="x1"]/..'):
        x1 = int(fh.find('int32[@name="x1"]').attrib['value'])
        y1 = int(fh.find('int32[@name="y1"]').attrib['value'])
        x2 = int(fh.find('int32[@name="x2"]').attrib['value'])
        y2 = int(fh.find('int32[@name="y2"]').attrib['value'])
        left, right = min(x1, x2), max(x1, x2)
        top, bottom = min(y1, y2), max(y1, y2)

        mbr_left = min(mbr_left, left + 30)
        mbr_right = max(mbr_right, right - 30)
        mbr_top = min(mbr_top, top - 300)
        # 걸을 수 없는 수직 벽은 bottom 갱신에서 제외
        if left != right:
            mbr_bottom = max(mbr_bottom, bottom + 10)

    # 발판이 없거나 수직 벽뿐인 맵은 크기 계산 불가
    if mbr_left == float('inf') or mbr_bottom == float('-inf'):
        return None

    # VR 경계로 클램프 (값이 0이거나 없으면 미적용)
    vr_left = find_info_int(root, 'VRLeft')
    vr_right = find_info_int(root, 'VRRight')
    vr_top = find_info_int(root, 'VRTop')
    vr_bottom = find_info_int(root, 'VRBottom')
    if vr_left != 0 and mbr_left < vr_left + 20:
        mbr_left = vr_left + 20
    if vr_right != 0 and mbr_right > vr_right - 20:
        mbr_right = vr_right - 20
    if vr_top != 0 and mbr_top < vr_top + 65:
        mbr_top = vr_top + 65
    if vr_bottom != 0 and mbr_bottom > vr_bottom:
        mbr_bottom = vr_bottom

    # inflate(10, 10)
    mbr_left -= 10
    mbr_top -= 10
    mbr_right += 10
    mbr_bottom += 10

    return mbr_right - mbr_left, mbr_bottom - mbr_top


def calc_mob_capacity(root, mob_rate, foothold_size):
    """비교용 수용량. 고정값이 없으면 구형 BMS 면적식을 쓴다."""
    # 고정 수용량이 지정된 맵은 그 값을 그대로 사용
    fixed_capacity = find_info_int(root, 'fixedMobCapacity')
    if fixed_capacity > 0:
        return fixed_capacity

    map_width, map_height = foothold_size if foothold_size is not None else (0, 0)
    width = max(800, map_width)
    height = max(600, map_height - 450)
    capacity = width * height * Fraction(str(mob_rate)) // 128000
    return max(1, min(MAX_MOB_CAPACITY, capacity))


def use_spawn_points(root, spawn_point_count):
    """개인화 포스 사냥터에서는 지점 수를 우선한다. KMS 1.2.422 공개표 대조 결과."""
    # 고정 수용량과 공개표의 최대 젠 수(40)를 초과하는 배치는 수용량 기준을 유지한다.
    if find_info_int(root, 'fixedMobCapacity') > 0 or spawn_point_count > MAX_MOB_CAPACITY:
        return False
    return find_info_int(root, 'individualHuntField') == 1 and (
        find_info_int(root, 'barrierArc') > 0 or find_info_int(root, 'barrierAut') > 0
    )


def parse_spawns(root, mob_dict):
    """경험치 계산용 (몬스터 ID, 젠 주기) 목록과 크기 계산용 스폰 좌표를 구한다."""
    spawn_points = []
    positions = []
    for mob in root.findall('./dir[@name="life"]//string[@name="type"][@value="m"]/..'):
        mob_id = int(mob.find('string[@name="id"]').attrib['value'])
        values = {node.get('name'): node.get('value') for node in mob.findall('int32')}
        spawn_points.append((mob_id, int(values.get('mobTime', 0))))

        # 지상 몹은 발판 높이, 공중 몹은 공중에 배치된 높이를 우선한다.
        x = values.get('x')
        if mob_dict.get(mob_id, {}).get('flying'):
            y = values.get('y', values.get('cy'))
        else:
            y = values.get('cy', values.get('y'))
        if x is not None and y is not None:
            positions.append((int(x), int(y)))
    return spawn_points, positions


def calc_spawn_size(positions):
    """모든 몬스터의 최초 스폰 지점을 감싸는 직사각형의 너비와 높이."""
    if not positions:
        return None
    xs, ys = zip(*positions)
    return max(xs) - min(xs), max(ys) - min(ys)


def parse_spawn_tick(value):
    try:
        tick = value if isinstance(value, Fraction) else Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        raise ValueError('젠 주기는 양수여야 합니다.') from None
    if tick <= 0:
        raise ValueError('젠 주기는 양수여야 합니다.')
    return tick


def timed_spawn_probability(mob_time, tick=SPAWN_TICK):
    """즉시 처치 후 균등 대기시간을 다음 틱으로 올림한 평균 간격의 역수."""
    if mob_time <= 0:
        raise ValueError('시간 젠은 mobTime이 양수인 지점에만 적용합니다.')

    # 대기시간을 틱 단위로 환산해 ceil(x)의 구간 평균을 구한다.
    # 매번 처치 시점이 틱에 맞춰져 있어 다음 틱까지의 대기는 균등하지 않다.
    def integrated_ceil(x):
        n = int(x)
        return n * (n + 1) // 2 + (x - n) * (n + 1)

    tick = parse_spawn_tick(tick)
    start = Fraction(13 * mob_time, 10) / tick
    end = 2 * mob_time / tick
    return (end - start) / (integrated_ceil(end) - integrated_ceil(start))


def timed_spawn_distribution(timed_spawns, tick):
    """독립적으로 준비된 시간 젠 수별 가중치와 가중 경험치 합을 구한다."""
    # outcomes[k]는 k개 지점이 준비된 경우의 (정수 가중치 합, 경험치 × 가중치의 합).
    # 각 지점이 준비된 경우와 대기 중인 경우로 나눠 누적하고 마지막에 한 번만 나눈다.
    outcomes = [(1, 0)]
    for exp, mob_time in timed_spawns:
        p = timed_spawn_probability(mob_time, tick)
        ready = p.numerator
        waiting = p.denominator - ready
        updated = [[0, 0] for _ in range(len(outcomes) + 1)]
        for count, (weight, total_exp) in enumerate(outcomes):
            updated[count][0] += weight * waiting
            updated[count][1] += total_exp * waiting
            updated[count + 1][0] += weight * ready
            updated[count + 1][1] += (total_exp + exp * weight) * ready
        outcomes = updated
    return outcomes


def calc_exp_per_minute(spawn_points, mob_dict, capacity, spawn_tick=SPAWN_TICK):
    """솔로 즉시 처치 기준 분당 기본 경험치. CSV로 내보낼 때만 정수로 버린다."""
    tick = parse_spawn_tick(spawn_tick)
    normal_exps = []
    timed_spawns = []
    for mob_id, mob_time in spawn_points:
        exp = mob_dict.get(mob_id, {}).get('exp', 0)
        if mob_time == 0:
            normal_exps.append(exp)
        elif mob_time > 0:
            timed_spawns.append((exp, mob_time))
        # mobTime == -1 은 맵 리셋 시 1회만 스폰되므로 제외

    n = len(normal_exps)
    slots = max(0, int(min(capacity, n + len(timed_spawns))))
    if not slots:
        return Fraction(0)
    if not timed_spawns:
        return Fraction(sum(normal_exps) * slots, n) * 60 / tick
    if slots == n + len(timed_spawns):
        # 자리가 충분하면 지점별 기댓값을 바로 더할 수 있다.
        timed_exp = sum(exp * timed_spawn_probability(t, tick) for exp, t in timed_spawns)
        return (sum(normal_exps) + timed_exp) * 60 / tick

    normal_avg = Fraction(sum(normal_exps), n) if n else 0
    outcomes = timed_spawn_distribution(timed_spawns, tick)
    weighted_exp = 0
    for count, (weight, timed_exp) in enumerate(outcomes):
        # 시간 젠 우선. 빈자리가 모자라면 준비된 시간 젠 중 균등하게 선택한다고 가정한다.
        if count > slots:
            weighted_exp += Fraction(timed_exp * slots, count)
        else:
            weighted_exp += timed_exp + weight * min(n, slots - count) * normal_avg
    return weighted_exp * 60 / (tick * sum(weight for weight, _ in outcomes))


def load_map(spawn_tick=SPAWN_TICK):
    """맵 ID별로 비교용 수치 두 가지와 추천 기준을 계산한다."""
    spawn_tick = parse_spawn_tick(spawn_tick)
    map_dict = defaultdict(dict)

    mob_dict = load_mob()
    map_name_dict = load_map_name()

    for path in (DATA_DIR / 'Map').rglob('*.xml'):
        tree = parse(path)
        root = tree.getroot()

        # 해당 맵 아이디 구하기
        map_id = int(root.attrib['name'].split('.')[0])

        # 맵 이름이 없는 맵은 패스
        if map_id not in map_name_dict:
            continue

        # 몬스터 없는 맵이면 패스
        spawn_points, positions = parse_spawns(root, mob_dict)
        if not spawn_points:
            continue

        # 맵 이름과 거리 이름 구하기
        map_dict[map_id]['streetName'] = map_name_dict[map_id]['streetName']
        map_dict[map_id]['mapName'] = map_name_dict[map_id]['mapName']

        # 수용량 배율(mobRate) 구하기 (없는 맵은 기본값 1.0)
        mob_rate_node = root.find('./dir[@name="info"]/single[@name="mobRate"]')
        mob_rate = float(mob_rate_node.attrib['value'] if mob_rate_node is not None
                         else find_info_int(root, 'mobRate', 1))
        map_dict[map_id]['mobRate'] = mob_rate

        # 해당 맵에 있는 몬스터 스폰 포인트 구하기
        map_dict[map_id]['spawnPointCount'] = len(spawn_points)

        # CSV에 표시할 크기는 몬스터가 처음 나오는 지점만으로 구한다.
        map_size = calc_spawn_size(positions)
        if map_size is not None:
            map_dict[map_id]['mapWidth'], map_dict[map_id]['mapHeight'] = map_size
            map_dict[map_id]['mapArea'] = map_size[0] * map_size[1]
        else:
            map_dict[map_id]['mapWidth'] = ''
            map_dict[map_id]['mapHeight'] = ''
            map_dict[map_id]['mapArea'] = ''

        capacity = calc_mob_capacity(root, mob_rate, calc_foothold_size(root))
        map_dict[map_id]['mobCapacity'] = capacity

        # 평균 레벨 구하기
        levels = [mob_dict[mob_id]['level'] for mob_id, _ in spawn_points
                  if mob_id in mob_dict and mob_dict[mob_id]['level'] is not None]
        map_dict[map_id]['avgLevel'] = sum(levels) // len(levels) if levels else 0

        # 수용량이 충분하면 스폰 지점 기준과 동일하다.
        full = calc_exp_per_minute(spawn_points, mob_dict, len(spawn_points), spawn_tick)
        capped = full if capacity >= len(spawn_points) else calc_exp_per_minute(
            spawn_points, mob_dict, capacity, spawn_tick
        )
        map_dict[map_id]['expPerMinCap'] = int(capped)
        map_dict[map_id]['expPerMinFull'] = int(full)
        by_points = use_spawn_points(root, len(spawn_points))
        map_dict[map_id]['basis'] = '스폰 지점' if by_points else '수용량'
        map_dict[map_id]['expPerMin'] = int(full if by_points else capped)

    return map_dict


def main(argv=None):
    parser = argparse.ArgumentParser(description='솔로 즉시 처치 기준 맵별 분당 기본 경험치를 계산합니다.')
    parser.add_argument('--spawn-tick', default=SPAWN_TICK, metavar='초',
                        help='평균 젠 주기(초). 기본값 %(default)s')
    parser.add_argument('--output', type=Path, default=CSV_PATH, metavar='CSV',
                        help='저장할 CSV 경로. 기본값 %(default)s')
    args = parser.parse_args(argv)
    try:
        tick = parse_spawn_tick(args.spawn_tick)
    except ValueError as exc:
        parser.error(str(exc))
    maps = load_map(tick)

    with args.output.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['ID', '거리 이름', '맵 이름', '평균 레벨', '맵 너비', '맵 높이', '맵 면적',
                         '수용량 배율', '몹 수용량', '스폰 지점 수', '분당 경험치(수용량 기준)', '분당 경험치(스폰 지점 기준)',
                         '적용 기준', '분당 경험치(추정)'])
        for map_id, data in maps.items():
            writer.writerow([map_id, data['streetName'], data['mapName'], data['avgLevel'],
                             data['mapWidth'], data['mapHeight'], data['mapArea'],
                             data['mobRate'], data['mobCapacity'], data['spawnPointCount'],
                             data['expPerMinCap'], data['expPerMinFull'], data['basis'], data['expPerMin']])


if __name__ == '__main__':
    main()
