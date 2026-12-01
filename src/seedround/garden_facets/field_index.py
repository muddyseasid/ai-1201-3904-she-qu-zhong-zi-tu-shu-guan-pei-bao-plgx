from collections import defaultdict
import re

from ..model import Candidate
from .contracts import normalized


#: 每深一级类目路径给予的相关性乘数增量；深度 1（泛上级）为基准 1.0。
CATEGORY_DEPTH_STEP = 0.10
#: 单条类目路径的乘数上限，避免超长路径把分数抬到失真。
CATEGORY_DEPTH_CAP = 1.5

#: 随 facets 同行的运营参数，由 kit_check / growing_calendar 直接消费，
#: 不是目录类目轴；即使取值含路径分隔符也不参与类目解析。
OPERATOR_FACETS = frozenset({'qty', 'prior_crop', 'label', 'avoid'})


def chunks(value):
    return tuple(dict.fromkeys(re.findall(r'[^\W_]+', normalized(value))))


def path_values(values):
    expanded = set()
    for raw in values:
        path = raw.split('/')
        expanded.update('/'.join(path[:length]) for length in range(1,len(path)+1))
    return expanded


def path_depth(value):
    """Number of non-empty segments in a slash-separated category path."""
    return len([segment for segment in normalized(value).split('/') if segment])


def depth_factor(depth):
    """Monotone specificity weight: a finer path outscores a broad ancestor."""
    return min(CATEGORY_DEPTH_CAP, 1.0 + CATEGORY_DEPTH_STEP * max(0, depth - 1))


def build(rows, policy, previous, changed):
    lookup = defaultdict(lambda: defaultdict(list))
    for key, row in sorted(rows.items()):
        for field, value in row['facets'].items():
            for path in sorted(path_values([normalized(value)])):
                lookup[field][path].append(key)
    table = {key: {'title': normalized(row['title']), 'tags': [normalized(tag) for tag in row['tags']]}
             for key, row in rows.items()}
    return {'lookup': lookup, 'table': table, 'aliases': policy.aliases, 'query_max': policy.term_cap}


def facet_mask(lookup, constraints):
    included = None
    for key, desired in constraints.items():
        if key not in lookup:
            return set()
        options = [normalized(part) for part in desired.split(',') if part.strip()]
        choices = set().union(*(lookup[key].get(part, ()) for part in options))
        included = choices if included is None else choices.intersection(included)
        if not included:
            break
    return included


def frontier(index, request):
    constraints = {}
    # Operator fields travel with the request. The index only applies declared dimensions.
    for label, requested in request.facets.items():
        if label in index['lookup']:
            constraints[label] = requested
    return facet_mask(index['lookup'], constraints), constraints


def label_strength(value):
    split = [segment for segment in value.split('/') if segment]
    return 1/(max(1,len(split)))


def category_resolution(index, request):
    """Resolve every requested facet category against the compiled path index.

    Request facets carry both catalog category filters and operator parameters
    (``qty``, ``prior_crop``, ``label``, ``avoid`` ...). A scalar value on a
    dimension the index does not declare is therefore treated as an operator
    field and left alone. A category constraint is unresolved when:

    * the dimension is a declared catalog dimension but none of its requested
      paths are indexed (the requested horticulture category is unknown), or
    * the dimension itself is absent from the index while the value is a
      slash path (a path-shaped category axis the catalog does not know).

    An unresolved category blocks retrieval instead of silently widening to
    generic/broad results. Comma-separated unions keep their same-field OR
    semantics: they only block when no option resolves.
    """
    lookup = index['lookup']
    dimensions = {}
    unknown = []
    blocked = False
    for label, requested in request.facets.items():
        if label in OPERATOR_FACETS:
            dimensions[label] = {'options': [normalized(part) for part in requested.split(',') if part.strip()],
                                  'known_dimension': label in lookup, 'resolved': [],
                                  'unknown': [], 'operator': True}
            continue
        options = [normalized(part) for part in requested.split(',') if part.strip()]
        known_dimension = label in lookup
        table = lookup[label] if known_dimension else None
        entry = {'options': options, 'known_dimension': known_dimension,
                 'resolved': [], 'unknown': [], 'operator': False}
        for option in options:
            hits = table.get(option, ()) if table is not None else ()
            if hits:
                entry['resolved'].append(option)
                continue
            path_like = '/' in option
            if known_dimension or path_like:
                entry['unknown'].append(option)
                unknown.append({'dimension': label, 'path': option,
                                'reason': 'CATEGORY_PATH_UNKNOWN'})
        is_category = known_dimension or any('/' in option for option in options)
        if is_category and not entry['resolved']:
            blocked = True
        dimensions[label] = entry
    return {'blocked': blocked, 'dimensions': dimensions, 'unknown': unknown}


def explain(index, key, constraints):
    preferences = {}
    for dimension, query in constraints.items():
        table = index['lookup'][dimension]
        values = []
        for search in query.split(','):
            option = normalized(search)
            if key not in table.get(option, []):
                continue
            values.append(option)
        preferences[dimension] = sorted(set(values),key=lambda value:(label_strength(value),value))
    return preferences


def category_score(index, key, row, constraints):
    """Return ``(factor, detail)`` rewarding the finest matched category path.

    The mask guarantees each constraint option is a prefix of the candidate's
    own facet path. Scoring the candidate's path depth makes a fine-path
    category hit strictly outrank a hit that only sits on a broad ancestor,
    while staying per-candidate (batch composition cannot move scores).
    """
    factors = []
    detail = {}
    facets = row.get('facets', {})
    for dimension, desired in constraints.items():
        table = index['lookup'][dimension]
        raw = facets.get(dimension)
        if raw is None:
            continue
        options = [normalized(part) for part in desired.split(',') if part.strip()]
        if not any(key in table.get(option, ()) for option in options):
            continue
        depth = path_depth(raw)
        if depth <= 0:
            continue
        factor = depth_factor(depth)
        factors.append(factor)
        detail[dimension] = {'path': normalized(raw), 'depth': depth,
                             'score_factor': round(factor, 7)}
    return (max(factors) if factors else 1.0), detail


def search(index, rows, request):
    resolution = category_resolution(index, request)
    full = normalized(request.query)
    keyword = index['aliases'].get(full, full)
    terms = chunks(keyword)[:index['query_max']]
    restrict, selected_facets = frontier(index,request)
    if resolution['blocked']:
        # Unknown horticulture category: deterministic empty recall with an
        # explicit reason, never a silent fallback to the broad pool.
        resolution['recalled'] = 0
        return [], resolution
    if not terms and not selected_facets:
        resolution['recalled'] = 0
        return [], resolution
    pool = sorted(rows if restrict is None else restrict.intersection(rows))
    selected = []
    for key in pool:
        row = index['table'][key]
        source_row = rows[key]
        title_hits = [term for term in terms if term in row['title']]
        tag_hits = [term for term in terms if any(term in tag for tag in row['tags'])]
        coverage = len(set(title_hits + tag_hits)) / len(terms) if terms else 1.0
        if coverage < .5:
            continue
        emph = len(title_hits) / len(terms) if terms else 1.0
        text_score = coverage*.7 + emph*.3
        category_factor, category_paths = category_score(index, key, source_row, selected_facets)
        relevance = text_score * category_factor
        proof = {'type': 'facet_match', 'matched_terms': sorted(set(title_hits + tag_hits)),
                 'fields': explain(index,key,selected_facets),
                 'category_paths': category_paths,
                 'category_factor': round(category_factor, 7)}
        selected.append(Candidate(key, source_row, relevance, (proof,), source='facets'))
    resolution['recalled'] = len(selected)
    return selected, resolution


def query(index, rows, request):
    selected, _resolution = search(index, rows, request)
    return selected
