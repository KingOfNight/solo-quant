from enum import Enum,unique

@unique
class Stocks(Enum):
    Apple='AAPL'
    Amazon='AMZN'
    Microsoft='MSFT'
    Google='GOOG'
    Bili='BILI'
    Alibaba='BABA'
    Futu='FUTU'
    Seagroup='SE'
    # 量子科技
    IonQ='IONQ'
    Rigetti='RGTI'
    DWave='QBTS'
    QuantumComputing='QUBT'
    Arqit='ARQQ'
