"""策略参数合并与校验（em-backtrader/strategy_loader.py）单元测试。不打网络、不建库。

这两个函数支撑「运行中」页要回答的那个问题：**这条策略现在到底在用什么参数跑**。

过去页面只能渲染启用时存下的覆盖快照，而执行器实际用的是「策略默认值 ⊕ 覆盖」
（ib_connect/executor._load_signal）。用空快照启用的策略在页面上显示成"没有参数"，
它却正带着一整套默认值在跑——「看到的」和「跑的」不是一回事。

校验则是为了让错参数在**写入时**就被拦下：写进去后要到执行时才炸，而那条路径
过去会退化成"今日无下单意图"，表现为连续数周风平浪静。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'em-backtrader'))

from strategy_loader import (  # noqa: E402
    default_params, effective_params, validate_params,
)


class FakeStrategy:
    """只需要 __param_schema__ —— 合并与校验都不碰 backtrader。"""
    __param_schema__ = [
        {'arg': 'lot_cash', 'label': '单档金额', 'type': 'int',
         'default': 10000, 'min': 1000, 'max': 100000},
        {'arg': 'vol_weight', 'label': '波动权重', 'type': 'float',
         'default': 1.0, 'min': 0.0, 'max': 1.0},
        {'arg': 'use_dividend', 'label': '计入股息', 'type': 'bool', 'default': True},
    ]


class NoSchemaStrategy:
    pass


# ── 有效参数合并 ──────────────────────────────────────────

def test_empty_overrides_still_show_all_defaults():
    """**核心用例**：用空快照启用的策略，页面必须显示它实际在跑的那套默认值，
    而不是一片空白。"""
    rows = effective_params(FakeStrategy, {})
    assert [r['arg'] for r in rows] == ['lot_cash', 'vol_weight', 'use_dividend']
    assert all(r['overridden'] is False for r in rows)
    assert {r['arg']: r['value'] for r in rows} == {
        'lot_cash': 10000, 'vol_weight': 1.0, 'use_dividend': True}


def test_override_is_marked_and_default_kept_for_comparison():
    rows = {r['arg']: r for r in effective_params(FakeStrategy, {'vol_weight': 0.5})}
    assert rows['vol_weight']['value'] == 0.5
    assert rows['vol_weight']['overridden'] is True
    assert rows['vol_weight']['default'] == 1.0     # 保留默认值供页面对比
    assert rows['lot_cash']['overridden'] is False


def test_override_equal_to_default_is_not_marked_as_changed():
    """存了个与默认值相同的值不算"改过"——否则页面会把一堆没动过的参数标红。"""
    rows = {r['arg']: r for r in effective_params(FakeStrategy, {'vol_weight': 1.0})}
    assert rows['vol_weight']['overridden'] is False


def test_unknown_override_is_surfaced_not_dropped():
    """快照里有、策略不认识的参数会让执行时直接抛错。必须显式暴露出来，
    否则表现为"某天起再也没有信号"而不是一条报错。"""
    rows = {r['arg']: r for r in effective_params(FakeStrategy, {'vol_weigth': 0.5})}
    assert rows['vol_weigth']['unknown'] is True
    assert rows['vol_weigth']['value'] == 0.5


def test_no_schema_yields_no_rows():
    assert effective_params(NoSchemaStrategy, {'x': 1}) == [
        {'arg': 'x', 'label': 'x', 'type': None, 'default': None, 'value': 1,
         'overridden': True, 'unknown': True, 'min': None, 'max': None}]


def test_default_params_unchanged():
    assert default_params(FakeStrategy) == {
        'lot_cash': 10000, 'vol_weight': 1.0, 'use_dividend': True}


# ── 校验 ──────────────────────────────────────────────────

def test_valid_params_pass():
    assert validate_params(FakeStrategy, {'lot_cash': 20000, 'vol_weight': 0.5}) is None


def test_typo_in_param_name_is_rejected_with_suggestions():
    """错一个字母就足以让策略再也跑不起来。报错要带上可选项，否则只能翻代码。"""
    err = validate_params(FakeStrategy, {'vol_weigth': 0.5})
    assert err and 'vol_weigth' in err and 'vol_weight' in err


@pytest.mark.parametrize('params,frag', [
    ({'vol_weight': 1.5}, '高于上限'),
    ({'vol_weight': -0.1}, '低于下限'),
    ({'lot_cash': 100}, '低于下限'),
])
def test_out_of_range_is_rejected(params, frag):
    err = validate_params(FakeStrategy, params)
    assert err and frag in err


def test_non_integer_for_int_param_is_rejected():
    assert '整数' in validate_params(FakeStrategy, {'lot_cash': 1500.5})


def test_string_number_is_rejected_not_coerced():
    """"20000" 不该被悄悄修成 20000——静默强转会把错误一路带进回测结果。"""
    err = validate_params(FakeStrategy, {'lot_cash': '20000'})
    assert err and '数值' in err


def test_bool_param_rejects_number():
    """True/1 在 Python 里相等，但参数意图不同，不能混。"""
    assert '真/假' in validate_params(FakeStrategy, {'use_dividend': 1})


def test_bool_param_accepts_bool():
    assert validate_params(FakeStrategy, {'use_dividend': False}) is None


def test_empty_params_pass():
    assert validate_params(FakeStrategy, {}) is None
    assert validate_params(FakeStrategy, None) is None


def test_strategy_without_schema_is_not_blocked():
    """没声明 schema 就无从校验。此时放行而非拦截——拿"无从判断"当"不合法"
    会把一个无关问题伪装成参数错误。"""
    assert validate_params(NoSchemaStrategy, {'anything': 123}) is None


# ── 类缓存不能让「实际加载版本」变成谎话 ──────────────────

_STRAT_SRC = '''
import backtrader as bt


class T(bt.Strategy):
    params = (('n', 5),)
    __param_schema__ = [{'arg': 'n', 'label': 'N', 'type': 'int', 'default': 5}]
'''


def _write_strategy(tmp_path, name='s.py'):
    p = tmp_path / name
    p.write_text(_STRAT_SRC, encoding='utf-8')
    return str(p)


def test_repeated_load_reuses_the_same_class(tmp_path):
    """必须命中缓存：backtrader 元类按 __module__ 查类，反复 exec_module 会造出
    同名不同身份的类，isinstance 判断会失效。"""
    import strategy_loader as sl
    script = _write_strategy(tmp_path)
    assert sl.load_strategy_cls('t', script_path=script) is \
           sl.load_strategy_cls('t', script_path=script)


def test_edited_script_is_reloaded_not_served_from_cache(tmp_path):
    """🔴 只按 strategy_id 缓存时，常驻的 scheduler 进程（一跑好几天）会永远握着
    首次加载的那个类：脚本改了它照旧跑旧代码，页面显示的却是新版本号——
    「看到的」与「跑的」从此分家。缓存键带上 mtime 才能让版本号不说谎。"""
    import os
    import strategy_loader as sl
    script = _write_strategy(tmp_path)
    first = sl.load_strategy_cls('t', script_path=script)

    st = os.stat(script)
    os.utime(script, (st.st_atime, st.st_mtime + 10))
    assert sl.load_strategy_cls('t', script_path=script) is not first
