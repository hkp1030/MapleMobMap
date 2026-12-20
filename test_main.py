import csv
import io
import tempfile
import unittest
from contextlib import redirect_stderr
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

import main


def int_nodes(**values):
    return ''.join(f'<int32 name="{key}" value="{val}"/>' for key, val in values.items())


def field(**values):
    return fromstring(f'<dir><dir name="info">{int_nodes(**values)}</dir></dir>')


def life_entry(mob_id, kind='m', **values):
    return (f'<dir><string name="type" value="{kind}"/><string name="id" value="{mob_id}"/>'
            f'{int_nodes(**values)}</dir>')


class FieldTest(unittest.TestCase):
    def test_spawn_size_uses_monster_positions_only(self):
        root = fromstring(f'''<dir><dir name="life">
            {life_entry(1, kind='n', x=-9000, cy=5000)}
            {life_entry(1, x=-4930, y=95, cy=119, rx0=-4988, rx1=-3319)}
            {life_entry(1, x=-3357, cy=0, mobTime=10)}
            <dir name="group">{life_entry(2, x=-4000, y=-357, mobTime=-1)}</dir>
        </dir></dir>''')
        points, positions = main.parse_spawns(root, {})
        self.assertEqual(points, [(1, 0), (1, 10), (2, -1)])
        self.assertEqual(positions, [(-4930, 119), (-3357, 0), (-4000, -357)])
        self.assertEqual(main.calc_spawn_size(positions), (1573, 476))

    def test_missing_coordinates_do_not_add_a_point_at_the_origin(self):
        root = fromstring(f'''<dir><dir name="life">
            {life_entry(1, x=50)}
            {life_entry(2, y=-70)}
            {life_entry(3, x=0, cy=30)}
        </dir></dir>''')
        points, positions = main.parse_spawns(root, {})
        self.assertEqual(len(points), 3)
        self.assertEqual(positions, [(0, 30)])
        self.assertEqual(main.calc_spawn_size(positions), (0, 0))
        self.assertEqual(main.calc_spawn_size([(-15, 30), (0, 30), (0, 30)]), (15, 0))
        self.assertIsNone(main.calc_spawn_size([]))

    def test_personal_force_fields_keep_both_estimates(self):
        # 동굴 아랫길, 빛이 약한 여름 4, 비아노스 상부 궤도 1의 덤프 수치
        cases = [
            ('barrierArc', (2030, 1085), 1.85, 18, 24, 446505, 85728960),
            ('barrierAut', (2933, 1143), 1.5, 23, 39, 2939616, 917160192),
            ('barrierAut', (2760, 1205), 1.0, 16, 40, 12371728, 3958952960),
        ]
        for barrier, size, rate, cap, count, exp, expected in cases:
            with self.subTest(size=size):
                root = field(individualHuntField=1, **{barrier: 100})
                self.assertEqual(main.calc_mob_capacity(root, rate, size), cap)
                self.assertTrue(main.use_spawn_points(root, count))
                self.assertEqual(main.calc_exp_per_minute([(1, 0)] * count, {1: {'exp': exp}}, count),
                                 expected)

    def test_other_fields_and_fixed_capacity(self):
        for root in (field(), field(individualHuntField=1), field(barrierArc=30),
                     field(individualHuntField=1, barrierAut=0)):
            self.assertFalse(main.use_spawn_points(root, 35))
        root = field(individualHuntField=1, barrierArc=30)
        self.assertFalse(main.use_spawn_points(root, 42))
        fixed = field(individualHuntField=1, barrierArc=30, fixedMobCapacity=70)
        self.assertFalse(main.use_spawn_points(fixed, 20))
        self.assertEqual(main.calc_mob_capacity(fixed, 1, None), 70)
        self.assertEqual(main.calc_mob_capacity(field(), 1, None), 3)
        self.assertEqual(main.calc_mob_capacity(field(), 0, None), 1)
        self.assertEqual(main.calc_mob_capacity(field(), 10, (4000, 1600)), 40)


class ExpTest(unittest.TestCase):
    def test_normal_points_are_weighted_by_multiplicity(self):
        mobs = {1: {'exp': 10}, 2: {'exp': 40}}
        points = [(1, 0), (1, 0), (2, 0), (2, -1)]
        self.assertEqual(main.calc_exp_per_minute(points, mobs, 2), 320)
        self.assertEqual(main.calc_exp_per_minute(points, mobs, float('inf')), 480)
        self.assertEqual(main.calc_exp_per_minute([(1, -1)], mobs, 1), 0)
        self.assertEqual(main.calc_exp_per_minute([], mobs, 1), 0)

    def test_no_rounding_before_final_floor(self):
        points = [(1, 0)] * 14 + [(2, 0)] * 9
        mobs = {1: {'exp': 91134}, 2: {'exp': 89159}}
        self.assertEqual(main.calc_exp_per_minute(points, mobs, 27, 7.0), 17814060)
        self.assertEqual(main.calc_exp_per_minute([(1, 0)], mobs, 1, 7.4), Fraction(91134 * 300, 37))

    def test_cooldown_is_rounded_up_to_a_tick(self):
        for seconds in (1, 2, 3):
            self.assertEqual(main.timed_spawn_probability(seconds), 1)
        # 13~20초 중 2초는 2틱, 나머지 5초는 3틱이 걸린다.
        self.assertEqual(main.timed_spawn_probability(10), Fraction(7, 19))
        self.assertEqual(main.timed_spawn_probability(10, 7), Fraction(7, 20))
        self.assertEqual(main.calc_exp_per_minute([(1, 1)] * 13, {1: {'exp': 5}}, 23), 520)

    def test_timed_points_share_capacity_before_normal_points(self):
        mobs = {1: {'exp': 80}, 2: {'exp': 120}, 3: {'exp': 10}}
        for t in (1, 10):
            points = [(1, t), (2, t), (3, 0)]
            p = main.timed_spawn_probability(t)
            empty = (1 - p) ** 2
            expected = 8 * (10 * empty + 100 * (1 - empty))
            self.assertEqual(main.calc_exp_per_minute(points, mobs, 1), expected)
            self.assertEqual(main.calc_exp_per_minute(points[::-1], mobs, 1), expected)
            self.assertEqual(main.calc_exp_per_minute(points, mobs, 3), 8 * (10 + 200 * p))
            self.assertEqual(main.calc_exp_per_minute(points, mobs, 0), 0)

    def test_unequal_timers_and_mixed_normal_spawns(self):
        mobs = {i: {'exp': exp} for i, exp in enumerate((80, 120, 10, 30))}
        points = [(0, 5), (1, 10), (2, 0), (3, 0)]
        p, q = Fraction(7, 12), Fraction(7, 19)
        # 한 자리일 때 두 시간 젠이 동시에 준비되면 둘 중 하나만 등장한다.
        one = 20 * (1 - p) * (1 - q) + 80 * p * (1 - q) + 120 * q * (1 - p) + 100 * p * q
        two = 80 * p + 120 * q + 20 * (2 - p - q)
        self.assertEqual(main.calc_exp_per_minute(points, mobs, 1), 8 * one)
        self.assertEqual(main.calc_exp_per_minute(points, mobs, 2), 8 * two)
        self.assertEqual(main.calc_exp_per_minute(points, mobs, 4), 8 * (80 * p + 120 * q + 40))

    def test_invalid_ticks(self):
        for tick in ('0', '-1', 'inf', 'NaN', '1/0', 'abc'):
            with self.assertRaises(ValueError):
                main.parse_spawn_tick(tick)
        for mob_time in (-1, 0):
            with self.assertRaises(ValueError):
                main.timed_spawn_probability(mob_time)


class ExportTest(unittest.TestCase):
    def test_reject_invalid_tick_before_loading_dump(self):
        errors = io.StringIO()
        with patch.object(main, 'load_map') as load, redirect_stderr(errors):
            with self.assertRaises(SystemExit) as exit_status:
                main.main(['--spawn-tick', '0'])
        load.assert_not_called()
        self.assertEqual(exit_status.exception.code, 2)
        self.assertIn('젠 주기는 양수', errors.getvalue())

    def test_xml_to_csv_without_local_dump(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for directory in ('String', 'Mob', 'Map'):
                (base / directory).mkdir()
            (base / 'String/Map.img.xml').write_text(
                '<dir><dir><dir name="1"><string name="mapName" value="테스트"/></dir>'
                '<dir name="2"/><dir name="3"/></dir></dir>', encoding='utf-8')
            for mob_id, level, extra in [(1, 60, '<int32 name="exp" value="25"/>'),
                                         (2, 80, '<string name="link" value="0000003"/>'),
                                         (3, 80, '<string name="link" value="0000004"/>'),
                                         (4, 80, '<int32 name="flySpeed" value="0"/>')]:
                (base / f'Mob/{mob_id}.xml').write_text(
                    f'<dir name="{mob_id}.img"><dir name="info">'
                    f'<int32 name="level" value="{level}"/>{extra}</dir></dir>', encoding='utf-8')
            life = ''.join(life_entry(i) for i in [1, 1, 2, 2])
            flat = ''.join(life_entry(i, x=j * 500, cy=30) for j, i in enumerate([1, 1, 2, 2]))
            for map_id, flag, entries in [(1, 1, life), (2, 0, flat)]:
                (base / f'Map/{map_id}.xml').write_text(
                    f'<dir name="{map_id}.img"><dir name="info"><int32 name="barrierArc" value="30"/>'
                    f'<int32 name="individualHuntField" value="{flag}"/></dir>'
                    f'<dir name="life">{entries}</dir></dir>', encoding='utf-8')
            (base / 'Map/3.xml').write_text(f'''<dir name="3.img">
                <dir name="foothold"><dir>{int_nodes(x1=-1020, x2=1020, y1=100, y2=100)}</dir></dir>
                <dir name="life">
                    {life_entry(1, x=-250, y=70, cy=100)}
                    {life_entry(2, x=150, y=-200, cy=100)}
                </dir></dir>''', encoding='utf-8')
            output = base / 'out.csv'
            with patch.object(main, 'DATA_DIR', base):
                main.main(['--output', str(output)])
                alternate = base / 'alternate.csv'
                main.main(['--output', str(alternate), '--spawn-tick', '7'])
            with output.open(encoding='utf-8-sig', newline='') as f:
                rows = {row['ID']: row for row in csv.DictReader(f)}
            self.assertEqual(rows['1']['평균 레벨'], '70')
            self.assertEqual(rows['1']['분당 경험치(수용량 기준)'], '300')
            self.assertEqual(rows['1']['분당 경험치(스폰 지점 기준)'], '400')
            self.assertEqual(rows['1']['적용 기준'], '스폰 지점')
            self.assertEqual(rows['1']['분당 경험치(추정)'], '400')
            self.assertEqual(rows['2']['적용 기준'], '수용량')
            self.assertEqual(rows['2']['분당 경험치(추정)'], '300')
            size_columns = ['맵 너비', '맵 높이', '맵 면적']
            self.assertEqual([rows['1'][key] for key in size_columns], ['', '', ''])
            self.assertEqual([rows['2'][key] for key in size_columns], ['1500', '0', '0'])
            self.assertEqual([rows['3'][key] for key in size_columns], ['400', '300', '120000'])
            # 발판 너비 2,000으로 계산한 수용량. 스폰 너비 400을 대입하면 3이 된다.
            self.assertEqual(rows['3']['몹 수용량'], '9')
            with alternate.open(encoding='utf-8-sig', newline='') as f:
                rows = {row['ID']: row for row in csv.DictReader(f)}
            self.assertEqual(rows['1']['분당 경험치(추정)'], '428')
            self.assertEqual(rows['2']['분당 경험치(추정)'], '321')


if __name__ == '__main__':
    unittest.main()
