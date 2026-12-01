from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
from math import isfinite
import re


class ContractError(ValueError):
    """Input cannot be represented by this service."""


class Conflict(ContractError):
    """A transaction conflicts with the active state."""


class Missing(ContractError):
    """The requested object cannot be resolved."""


def encoded(obj):
    opts = dict(ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':'))
    return json.dumps(obj,**opts)


def fingerprint(obj):
    return sha256(encoded(obj).encode('utf8')).hexdigest()


def guarantee(ok, field, failure):
    if not ok:
        raise ContractError(f'{field}: {failure}')


def mapping(obj, field):
    guarantee(isinstance(obj,dict),field,'OBJECT_REQUIRED')
    return obj


def text(obj, field, limit=256, *, blank=False):
    guarantee(isinstance(obj,str) and len(obj)<=limit,field,'TEXT_REQUIRED')
    cleaned = obj.strip()
    guarantee(blank or cleaned,field,'TEXT_REQUIRED')
    return cleaned


def identifier(obj, field):
    guarantee(isinstance(obj,str) and 1<=len(obj)<=80 and re.fullmatch(r'[\w.:-]+',obj),field,'INVALID_IDENTIFIER')
    return obj


def integer(obj, field, minimum=0, maximum=2**53-1):
    guarantee(type(obj) is int and minimum<=obj<=maximum,field,'INVALID_INTEGER')
    return obj


def number(obj, field, minimum=0.0, maximum=1.0):
    guarantee(type(obj) in (float,int) and minimum<=obj<=maximum and isfinite(obj),field,'INVALID_NUMBER')
    return float(obj)


def strings(obj, field, size=30):
    guarantee(isinstance(obj,(list,tuple)) and len(obj)<=size,field,'INVALID_LIST')
    checked = (text(item,field) for item in obj)
    return tuple(dict.fromkeys(checked))


def sequence(obj, field, maximum):
    guarantee(isinstance(obj,list) and len(obj)<=maximum,field,'INVALID_LIST')
    return obj


def dimensions(values, ceiling):
    raw = mapping(values,'facet values')
    guarantee(len(raw)<=ceiling,'facets','TOO_MANY_KEYS')
    return {identifier(k,'dimension name'):text(v,k) for k,v in raw.items()}


@dataclass(frozen=True)
class Request:
    query: str
    at: int
    region: str = 'central'
    actor: str = 'desk'
    roles: tuple = ()
    facets: Mapping = field(default_factory=dict)
    follow_up: str = ''
    limit: int = 5
    request_id: str = ''
    cursor: str = ''

    @classmethod
    def parse(cls, envelope):
        data = mapping(envelope,'request')
        fields = dict(query=text(data.get('query',''),'query',512,blank=True),at=integer(data.get('at'),'at'))
        literals = {'region':'central','actor':'desk'}
        for label, assume in literals.items():
            fields[label] = identifier(data.get(label,assume),label)
        optional = data.get('request_id')
        if 'request_id' in data:
            fields['request_id'] = identifier(optional,'request_id')
        for label, maxlen in (('follow_up',256),('cursor',600)):
            fields[label] = text(data.get(label,''),label,maxlen,blank=True)
        fields['roles'] = strings(data.get('roles',[]),'roles',16)
        fields['facets'] = dimensions(data.get('facets',{}),16)
        fields['limit'] = integer(data.get('limit',5),'limit',1,30)
        return cls(**fields)


@dataclass(frozen=True)
class Candidate:
    key: str
    row: Mapping
    relevance: float
    evidence: tuple = ()
    signal: float = 1.0
    source: str = 'catalog'
    # Soil-monitoring readiness tier assigned by the field calendar:
    # 0 = measured and heat target met, 1 = measured but incomplete/below target,
    # 2 = no soil observation (missing measurement), 9 = not assessed.
    # Lower tiers rank ahead so an unmeasured bag cannot jump over a verified lot.
    rank_tier: int = 9

    @property
    def score(self):
        return self.relevance * self.signal


@dataclass(frozen=True)
class Listing:
    key: str
    revision: int
    title: str
    body: str
    group: str
    region: str
    roles: list
    tags: list
    starts: int
    ends: int
    facets: dict
    attributes: dict

    @classmethod
    def decode(cls, item):
        source = mapping(item,'listing')
        active_at = integer(source.get('starts',0),'window start')
        stop = integer(source.get('ends',2**53-1),'window end')
        guarantee(active_at<stop,'ends','EMPTY_WINDOW')
        attrs = mapping(source.get('attributes',{}),'listing attributes')
        guarantee(len(attrs)<=40 and len(encoded(attrs))<=24000,'record','ATTRIBUTE_LIMIT')
        return cls(identifier(source.get('key'),'entry key'),integer(source.get('revision',1),'revision',1),
                   text(source.get('title'),'display name'),text(source.get('body',''),'body',8000,blank=True),
                   identifier(source.get('group','general'),'group'),identifier(source.get('region','central'),'region'),
                   list(strings(source.get('roles',[]),'roles',24)),list(strings(source.get('tags',[]),'tags')),
                   active_at,stop,dimensions(source.get('facets',{}),24),attrs)


def record(value):
    return asdict(Listing.decode(value))
