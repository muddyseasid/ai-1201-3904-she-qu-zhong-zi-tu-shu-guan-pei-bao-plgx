"""春播窗口地温排位回归。

覆盖任务要求的四条可执行排位契约：

1. 细路径类目得分高于泛上级命中（garden_facets 路径深度加权）；
2. 园艺类目未知时不得静默回落到泛结果（显式 CATEGORY_UNKNOWN / no_match）；
3. 补录发布后旧篮按激活代际失效，按当日观测重新排位；
4. 实测达标批次必须排到缺测批次之前（variety_basket 就绪层优先）。
"""

from tests.fixture import Base


AT = 12000  # 与样本同一时钟尺度；AT // 86400 == 0，soil.day 即当日索引


def soil_days(count=10, low=12, high=26):
    return [{'day': day, 'min': low, 'max': high} for day in range(count)]


def seed_record(key, *, title='春播园艺育苗袋', group='garden', facets=None,
                has_soil=True, clock=None, ends=200000, revision=1,
                tags=('春播',), stock=100):
    attributes = {
        'components': [
            {'kind': 'base', 'quantity': 1, 'window': [0, 10**9]},
            {'kind': 'guide', 'quantity': 1, 'window': [0, 10**9]},
        ],
        'sampler_stock': stock,
        'packed_day': 0,
    }
    if clock is not None:
        attributes['clock'] = clock
    if has_soil:
        attributes['soil'] = soil_days()
    return {'key': key, 'revision': revision, 'title': title, 'body': title,
            'region': 'central', 'group': group, 'roles': [], 'tags': list(tags),
            'facets': facets or {'class': '园艺'}, 'starts': 0, 'ends': ends,
            'attributes': attributes}


POLICY = {
    'aliases': {'春茬': '春播'},
    'selection': {'group_cap': 5},
    'guard': {'required_components': {'all': ['base', 'guide']},
              'prohibited': ['recalled']},
    'signal': {},
    'operation': {},
}


def registry(records, expected_epoch=0):
    return {'expected_epoch': expected_epoch, 'operator': 'spring-desk',
            'records': records, 'policy': POLICY}


def request_body(rid, facets, *, query='春播', at=AT, limit=5):
    return {'query': query, 'at': at, 'limit': limit, 'request_id': rid,
            'facets': facets}


class TestFinePathCategoryScore(Base):
    def publish_path_pair(self):
        self.desk.catalog.promote(registry([
            seed_record('broad_hit', facets={'class': '园艺'}),
            seed_record('fine_hit', facets={'class': '园艺/香草/罗勒'}),
        ]))
        return self.desk.catalog.read()

    def test_fine_path_relevance_exceeds_broad_ancestor(self):
        from seedround.garden_facets.service import retrieve
        from seedround.model import Request

        snapshot = self.publish_path_pair()
        query = Request.parse(request_body('path-score', {'class': '园艺'}))
        hits = {hit.key: hit for hit in retrieve(snapshot, query)}
        self.assertIn('fine_hit', hits)
        self.assertIn('broad_hit', hits)
        self.assertGreater(hits['fine_hit'].relevance, hits['broad_hit'].relevance)
        fine_detail = hits['fine_hit'].evidence[0]['category_paths']['class']
        broad_detail = hits['broad_hit'].evidence[0]['category_paths']['class']
        self.assertEqual(fine_detail['depth'], 3)
        self.assertEqual(broad_detail['depth'], 1)
        self.assertGreater(fine_detail['score_factor'], broad_detail['score_factor'])

    def test_resolution_reports_applied_paths(self):
        from seedround.garden_facets.service import inspect_query
        from seedround.model import Request

        snapshot = self.publish_path_pair()
        query = Request.parse(request_body('path-report', {'class': '园艺'}))
        _results, receipt = inspect_query(snapshot, query)
        category = receipt['category']
        self.assertFalse(category['blocked'])
        self.assertEqual(category['dimensions']['class']['resolved'], ['园艺'])
        self.assertEqual(category['unknown'], [])


class TestUnknownCategoryNoSilentBroadFallback(Base):
    def publish_broad_text_lot(self):
        self.desk.catalog.promote(registry([
            seed_record('generic', title='春播通用种袋', facets={'class': '菜园'}),
        ]))

    def test_unknown_value_on_known_dimension_is_explicit_no_match(self):
        self.publish_broad_text_lot()
        out = self.desk.find(request_body('unknown-value', {'class': '园艺/未知细类'}))
        self.assertEqual(out['status'], 'no_match')
        self.assertEqual(out['items'], [])
        self.assertEqual(out['reason'], 'CATEGORY_UNKNOWN')
        self.assertTrue(out['category']['blocked'])
        self.assertEqual(out['category']['unknown'][0]['dimension'], 'class')
        self.assertEqual(out['category']['unknown'][0]['reason'], 'CATEGORY_PATH_UNKNOWN')
        # 文本可命中的泛类目种袋不得被悄悄带进篮。
        self.assertEqual(out['recalled'], 0)

    def test_unknown_path_dimension_does_not_fall_back_to_text_pool(self):
        self.publish_broad_text_lot()
        out = self.desk.find(request_body('unknown-dim', {'garden_category': '园艺/香草'}))
        self.assertEqual(out['status'], 'no_match')
        self.assertEqual([item['key'] for item in out['items']], [])
        self.assertEqual(out['reason'], 'CATEGORY_UNKNOWN')
        self.assertTrue(out['category']['blocked'])

    def test_operator_scalar_facets_still_travel_to_calendar(self):
        self.publish_broad_text_lot()
        out = self.desk.find(request_body('operator-qty', {'class': '菜园', 'qty': '4'}))
        self.assertEqual(out['status'], 'ready')
        self.assertEqual([item['key'] for item in out['items']], ['generic'])


class TestMeasuredBeforeMissing(Base):
    def test_fine_measured_lot_beats_fresh_unmeasured_broad_lot(self):
        # 复现排位倒挂陷阱：缺测的泛上级袋拥有新鲜时钟与临近截止的时效加成，
        # 有实测、类目更细的良种信号陈旧。就绪层必须纠正顺序。
        measured = seed_record(
            'fine_measured', facets={'class': '园艺/香草/罗勒'},
            clock={'observed_at': AT - 50000, 'value': 0.4, 'slot_at': AT + 50000})
        missing = seed_record(
            'broad_missing', facets={'class': '园艺'}, has_soil=False, ends=AT + 300,
            clock={'observed_at': AT - 10, 'value': 1.0, 'slot_at': AT + 50})
        self.desk.catalog.promote(registry([measured, missing]))

        out = self.desk.find(request_body('spring-trap', {'class': '园艺'}))
        self.assertEqual(out['status'], 'ready')
        self.assertEqual([item['key'] for item in out['items']],
                         ['fine_measured', 'broad_missing'])
        self.assertEqual([item['readiness_tier'] for item in out['items']], [0, 2])
        checks = {item['key']: next(e for e in item['evidence']
                                    if e['type'] == 'operator_check')
                  for item in out['items']}
        self.assertEqual(checks['fine_measured']['sowing'], 'steady_soil')
        self.assertEqual(checks['fine_measured']['readiness'], 'measured_pass')
        self.assertEqual(checks['fine_measured']['soil_tier'], 0)
        self.assertEqual(checks['broad_missing']['sowing'], 'unverified_soil')
        self.assertEqual(checks['broad_missing']['soil_tier'], 2)
        positions = {item['key']: item['ranking_position'] for item in out['items']}
        self.assertEqual(positions['fine_measured'], 1)

    def test_group_cap_still_limits_slots_but_verified_wins_the_slot(self):
        policy = dict(POLICY, selection={'group_cap': 1})
        measured = seed_record('verified_same_group', group='legume',
                               facets={'class': '园艺/香草'},
                               clock={'observed_at': AT - 200, 'value': 0.9})
        missing = seed_record('missing_same_group', group='legume',
                              facets={'class': '园艺'}, has_soil=False, ends=AT + 100,
                              clock={'observed_at': AT - 5, 'value': 1.0, 'slot_at': AT + 20})
        self.desk.catalog.promote(registry([measured, missing]))
        self.desk.catalog.read()  # ensure generation visible
        # 直接用自定义策略发布一次：上面的 registry 已带 group_cap=5，这里重发策略修订。
        self.desk.catalog.promote(
            {'expected_epoch': 1, 'policy': policy})
        out = self.desk.find(request_body('cap-trap', {'class': '园艺'}))
        self.assertEqual([item['key'] for item in out['items']], ['verified_same_group'])
        self.assertEqual(out['items'][0]['readiness_tier'], 0)
        self.assertEqual(out['group_counts'], {'legume': 1})


class TestBackfillInvalidatesOldBasket(Base):
    def test_backfill_release_re_ranks_same_request_id(self):
        measured = seed_record('measured_lot', facets={'class': '园艺/香草'},
                               clock={'observed_at': AT - 200, 'value': 0.9})
        missing = seed_record('missing_lot', facets={'class': '园艺'}, has_soil=False,
                              ends=AT + 300,
                              clock={'observed_at': AT - 10, 'value': 1.0, 'slot_at': AT + 50})
        self.desk.catalog.promote(registry([measured, missing]))
        body = request_body('day-basket', {'class': '园艺'})

        first = self.desk.find(dict(body))
        self.assertEqual(first['epoch'], 1)
        self.assertEqual([item['key'] for item in first['items']],
                         ['measured_lot', 'missing_lot'])
        self.assertEqual(first['items'][1]['readiness_tier'], 2)
        old_basket = self.desk.receipts.recall_decision(1, 'day-basket')
        self.assertEqual(old_basket['epoch'], 1)

        # 当班补录缺测批次的当日地温观测，以修订号 2 发版。
        backfilled = seed_record(
            'missing_lot', revision=2, facets={'class': '园艺'}, ends=AT + 300,
            clock={'observed_at': AT - 10, 'value': 1.0, 'slot_at': AT + 50})
        publish = self.desk.catalog.promote(registry([backfilled], expected_epoch=1))
        self.assertEqual((publish['version'], publish['epoch']), (2, 2))

        reranked = self.desk.find(dict(body))
        self.assertEqual(reranked['epoch'], 2)
        self.assertEqual(reranked['run'], 'day-basket')
        by_key = {item['key']: item for item in reranked['items']}
        self.assertEqual(by_key['missing_lot']['readiness_tier'], 0)
        check = next(e for e in by_key['missing_lot']['evidence']
                     if e['type'] == 'operator_check')
        self.assertEqual(check['sowing'], 'steady_soil')
        self.assertEqual(check['readiness'], 'measured_pass')
        self.assertGreaterEqual(check['degree_days'], 12)

        # 同一激活代际内相同条件重试命中新篮，不再重算。
        replay = self.desk.find(dict(body))
        self.assertEqual(replay, reranked)

        # 旧篮仍按旧代际留存可查，但当前请求不再回放它。
        old_after = self.desk.receipts.recall_decision(1, 'day-basket')
        old_items = old_after['response']['items']
        self.assertEqual([item['key'] for item in old_items],
                         ['measured_lot', 'missing_lot'])
        self.assertEqual(old_items[1]['readiness_tier'], 2)

    def test_restart_keeps_backfilled_generation_and_basket(self):
        measured = seed_record('measured_lot', facets={'class': '园艺/香草'})
        self.desk.catalog.promote(registry([measured]))
        body = request_body('restart-basket', {'class': '园艺'})
        before = self.desk.find(dict(body))
        self.assertEqual(before['epoch'], 1)

        renewed = self.restart()
        after = renewed.find(dict(body))
        self.assertEqual(after, before)
        self.assertEqual(renewed.status()['version'], 1)
