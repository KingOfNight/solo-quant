"""IB 连接配置加载器。

配置文件：ib_connect/config.json
  - accounts.paper.port = 7497（TWS 模拟）
  - accounts.live.port  = 7496（TWS 正式）
  - active: 默认走哪个账户

解析优先级（高 → 低）：
  1. CLI 参数（--account / --ib-host / --ib-port / --ib-client-id）
  2. 环境变量（IB_ACCOUNT / IB_GATEWAY_HOST / IB_GATEWAY_PORT / IB_CLIENT_ID）
  3. config.json 中 active 账户

IB_GATEWAY_HOST / IB_GATEWAY_PORT 只对**默认账户**（IB_ACCOUNT，未设则 active）生效；
点名要另一个账户时，用 config.json 里该账户自己的地址。

典型用法：
  # 脚本里
  from ib_connect.config import add_ib_args, config_from_args, load_ib_config
  parser = argparse.ArgumentParser(...)
  add_ib_args(parser)
  args = parser.parse_args()
  cfg = config_from_args(args)           # → IBConfig(host, port, client_id, ...)
  client = get_client(host=cfg.host, port=cfg.port, client_id=cfg.client_id)

  # 服务/库里（无 argparse）
  cfg = load_ib_config()                 # 读 env + 配置文件
"""
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_CONFIG_PATH = Path(__file__).parent / 'config.json'


@dataclass(frozen=True)
class IBConfig:
    account: str
    host: str
    port: int
    client_id: int
    description: str = ''

    def describe(self) -> str:
        return f'{self.account}({self.description}) {self.host}:{self.port} client_id={self.client_id}'


def _load_file() -> dict:
    with open(_CONFIG_PATH, 'r', encoding='utf-8') as f:
        return json.load(f)


def load_ib_config(account: Optional[str] = None,
                   host: Optional[str] = None,
                   port: Optional[int] = None,
                   client_id: Optional[int] = None) -> IBConfig:
    """按优先级返回最终的 IB 连接配置。

    account='paper' | 'live' | None（None 时看 env IB_ACCOUNT / 文件 active 字段）
    """
    raw = _load_file()
    accounts = raw.get('accounts') or {}

    default_account = os.getenv('IB_ACCOUNT') or raw.get('active', 'paper')
    resolved_account = account or default_account
    if resolved_account not in accounts:
        raise ValueError(
            f'未知 IB 账户模式：{resolved_account}，可选：{list(accounts)}'
        )
    entry = accounts[resolved_account]

    # 环境里的地址属于默认账户，不能套到别的账户上：调度器启动时会把默认账户的端口导出到
    # 环境，默认是 live 时，account='paper' 曾因此解析成实盘端口 4001。
    is_default = resolved_account == default_account
    env_host = os.getenv('IB_GATEWAY_HOST') if is_default else None
    env_port = os.getenv('IB_GATEWAY_PORT') if is_default else None
    env_cid = os.getenv('IB_CLIENT_ID')       # 标识的是进程，与账户无关

    return IBConfig(
        account=resolved_account,
        host=host or env_host or entry.get('host', '127.0.0.1'),
        port=int(port if port is not None else (env_port or entry.get('port', 7497))),
        client_id=int(client_id if client_id is not None else (env_cid or entry.get('client_id', 1))),
        description=entry.get('description', ''),
    )


def add_ib_args(parser) -> None:
    """给 argparse.ArgumentParser 注册 IB 连接参数。"""
    parser.add_argument('--account', choices=['paper', 'live'], default=None,
                        help='IB 账户模式：paper=模拟(7497)、live=正式(7496)。'
                             '不传则读环境变量 IB_ACCOUNT / 配置文件 active 字段')
    parser.add_argument('--ib-host', default=None,
                        help='IB Gateway / TWS host（覆盖配置文件）')
    parser.add_argument('--ib-port', type=int, default=None,
                        help='IB API port（覆盖配置文件，覆盖 --account）')
    parser.add_argument('--ib-client-id', type=int, default=None,
                        help='IB client id（覆盖配置文件）')


def config_from_args(args) -> IBConfig:
    """从 argparse.Namespace 提取 IB 参数，与 env / 文件合并成 IBConfig。"""
    return load_ib_config(
        account=getattr(args, 'account', None),
        host=getattr(args, 'ib_host', None),
        port=getattr(args, 'ib_port', None),
        client_id=getattr(args, 'ib_client_id', None),
    )
