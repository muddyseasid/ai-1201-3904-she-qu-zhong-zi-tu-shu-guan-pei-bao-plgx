from dataclasses import replace

from seedround.sowing_proximity.contracts import Cohort
from seedround.variety_basket.service import choose_with_metrics
from seedround.model import Candidate, Request, record
from tests.fixture import Base, QUERY, SAMPLE


class TestSelection(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        row = record(SAMPLE)
        self.hit = Candidate(row['key'], row, 1.0, ({'type':'passage','begin':0,'end':len(row['body']),'match':1.0},))

    def select(self, hits, request=None, state=None):
        return choose_with_metrics(state or self.snapshot, request or self.request, Cohort(), hits)

    def test_empty_pool_has_zero_coverage_without_division(self):
        result = self.select([])
        self.assertEqual(result['status'], 'no_match')
        self.assertIsNone(result['selection_metrics']['mean_score'])
        self.assertEqual(result['selection_metrics']['eligible'], 0)

    def test_zero_feature_never_escapes_selection(self):
        response = self.select([replace(self.hit, signal=0.0)])
        self.assertEqual(response['items'], [])
        self.assertEqual(response['below_floor'], 1)

    def test_selection_reports_actual_rows(self):
        out = self.select([self.hit])
        self.assertEqual([item['key'] for item in out['items']], ['first'])
        self.assertEqual(out['selection_metrics']['shown'], 1)
        self.assertEqual(out['selection_metrics']['mean_score'], 1.0)

    def test_selected_rows_do_not_expose_private_attributes(self):
        row = self.hit.row | {'attributes': {'internal_reference':'HIDDEN_TOKEN', 'entity':'xyz'}}
        clean = self.select([replace(self.hit, row=row)])
        self.assertNotIn('HIDDEN_TOKEN', repr(clean))
        self.assertNotIn('attributes', clean['items'][0])

    def test_group_cap_and_clock_preserve_coverage(self):
        other = replace(self.hit,key='other',row=self.hit.row | {'group':'alt'},relevance=.72)
        duplicate = replace(self.hit,key='sibling',relevance=.95)
        result = self.select([other,duplicate,self.hit])
        self.assertEqual({x['key'] for x in result['items']},{'first','other'})
        self.assertEqual(result['group_counts'], {self.hit.row['group']:1,'alt':1})

    def test_temporal_bonus_max_is_bounded(self):
        from seedround.variety_basket.mix import Diversity, preferred
        rule = Diversity(1, .22, .2, 100, {})
        near = replace(self.hit, row=self.hit.row | {'ends':12001})
        far = replace(self.hit, row=self.hit.row | {'ends':15000})
        self.assertAlmostEqual(preferred(near,[],12000,rule) - preferred(far,[],12000,rule),.198)
