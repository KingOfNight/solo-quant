"""模拟盘 / 实盘路由的单元测试。绝不连 IB：连接一律换成假的。

背景：调度器启动时把默认账户的端口导出到环境，默认是 live 时，标着 paper 的订单会解析成
实盘端口；全进程又只留一个 IB 连接，先连过实盘的话，要模拟盘拿到的仍是实盘连接。
两条路径都会把模拟单下到实盘。
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ib_connect import client as ibc  # noqa: E402
from ib_connect import config as ibcfg  # noqa: E402
from ib_connect import executor as ex  # noqa: E402

PAPER_PORT, LIVE_PORT = 4002, 4001


class FakeClient:
    """账户号由端口决定，记录下过的单。"""
    accounts_by_port = {PAPER_PORT: ['DU1234567'], LIVE_PORT: ['U7654321']}
    opened, orders = [], []

    def __init__(self, host, port, client_id):
        self.port, self.connected = port, False
        FakeClient.opened.append(port)

    def start(self):
        self.connected = True
        return True

    def isConnected(self):
        return self.connected

    def get_accounts(self):
        return self.accounts_by_port[self.port]

    def place_order(self, contract, action, qty, order_type, price):
        FakeClient.orders.append((self.port, action, qty))
        return 1


@pytest.fixture
def ib(tmp_path, monkeypatch):
    """返回 set_default(account)：按调度器的方式把默认账户及其端口导出到环境。"""
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'active': 'live', 'accounts': {
        'paper': {'host': '127.0.0.1', 'port': PAPER_PORT, 'client_id': 1},
        'live': {'host': '127.0.0.1', 'port': LIVE_PORT, 'client_id': 1}}}))
    monkeypatch.setattr(ibcfg, '_CONFIG_PATH', path)
    monkeypatch.setattr(ibc, 'IBClient', FakeClient)
    # 新旧实现的连接缓存都清空，测试之间互不影响
    monkeypatch.setattr(ibc, '_clients', {}, raising=False)
    monkeypatch.setattr(ibc, '_instance', None, raising=False)
    monkeypatch.setattr(FakeClient, 'opened', [])
    monkeypatch.setattr(FakeClient, 'orders', [])
    for k in ('IB_ACCOUNT', 'IB_GATEWAY_HOST', 'IB_GATEWAY_PORT', 'IB_CLIENT_ID'):
        monkeypatch.delenv(k, raising=False)

    def set_default(account):
        cfg = ibcfg.load_ib_config(account=account)
        monkeypatch.setenv('IB_ACCOUNT', cfg.account)
        monkeypatch.setenv('IB_GATEWAY_HOST', cfg.host)
        monkeypatch.setenv('IB_GATEWAY_PORT', str(cfg.port))
        monkeypatch.setenv('IB_CLIENT_ID', str(cfg.client_id))
    return set_default


def order(account):
    return ex._place_order_ib('AAPL', 'BUY', 10, 100.0, account)


# ── 地址解析 ─────────────────────────────────────────────

def test_paper_never_resolves_to_the_exported_live_port(ib):
    ib('live')
    assert ibcfg.load_ib_config(account='paper').port == PAPER_PORT


def test_exported_port_still_applies_to_the_default_account(ib, monkeypatch):
    ib('live')
    monkeypatch.setenv('IB_GATEWAY_PORT', '7496')          # 例如改用 TWS
    assert ibcfg.load_ib_config().port == 7496
    assert ibcfg.load_ib_config(account='live').port == 7496
    assert ibcfg.load_ib_config(account='paper').port == PAPER_PORT


def test_explicit_port_beats_everything(ib):
    ib('live')
    assert ibcfg.load_ib_config(account='paper', port=7497).port == 7497


def test_client_id_identifies_the_process_not_the_account(ib, monkeypatch):
    """换账户也要沿用本进程的 client_id，否则会和别的进程撞号、被 Gateway 踢掉。"""
    ib('live')
    monkeypatch.setenv('IB_CLIENT_ID', '13')
    assert ibcfg.load_ib_config(account='paper').client_id == 13


# ── 共享连接 ─────────────────────────────────────────────

def test_connections_are_shared_per_address_only(ib):
    live = ibc.get_client('127.0.0.1', LIVE_PORT, 1)
    paper = ibc.get_client('127.0.0.1', PAPER_PORT, 1)
    assert (live.port, paper.port) == (LIVE_PORT, PAPER_PORT)
    assert ibc.get_client('127.0.0.1', LIVE_PORT, 1) is live      # 同一地址仍然复用


def test_dropped_connection_is_replaced(ib):
    first = ibc.get_client('127.0.0.1', PAPER_PORT, 1)
    first.connected = False
    assert ibc.get_client('127.0.0.1', PAPER_PORT, 1) is not first


# ── 下单 ─────────────────────────────────────────────────

def test_paper_order_goes_to_paper_on_a_live_instance(ib):
    ib('live')
    order('paper')
    assert FakeClient.orders == [(PAPER_PORT, 'BUY', 10)]


def test_paper_order_ignores_an_already_open_live_connection(ib):
    """IB 数据源先连上实盘，随后才轮到下单。"""
    ib('live')
    ibc.get_client('127.0.0.1', LIVE_PORT, 1)
    order('paper')
    assert FakeClient.orders == [(PAPER_PORT, 'BUY', 10)]


@pytest.mark.parametrize('accounts', [['U7654321'], ['DU1234567', 'U7654321'], []])
def test_paper_order_refused_unless_gateway_is_really_paper(ib, monkeypatch, accounts):
    """Gateway 的端口可以随意改：4002 上登录的也可能是实盘。以账户号为准。"""
    ib('paper')
    monkeypatch.setattr(FakeClient, 'accounts_by_port', {PAPER_PORT: accounts})
    with pytest.raises(RuntimeError, match='拒绝下单'):
        order('paper')
    assert FakeClient.orders == []


def test_paper_instance_refuses_live_orders_without_even_connecting(ib):
    ib('paper')
    with pytest.raises(RuntimeError, match='不允许实盘下单'):
        order('live')
    assert FakeClient.opened == [] and FakeClient.orders == []


def test_live_order_still_works_on_a_live_instance(ib):
    ib('live')
    order('live')
    assert FakeClient.orders == [(LIVE_PORT, 'BUY', 10)]


def test_live_order_refused_when_gateway_is_paper(ib, monkeypatch):
    ib('live')
    monkeypatch.setattr(FakeClient, 'accounts_by_port', {LIVE_PORT: ['DU1234567']})
    with pytest.raises(RuntimeError, match='模拟账户'):
        order('live')
    assert FakeClient.orders == []
