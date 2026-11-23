# MoatRadar

Maintenance and collaboration: read [MAINTENANCE.md](MAINTENANCE.md) and
[AGENTS.md](AGENTS.md). Existing `data/out` results predate the backtest accounting
fixes described there; do not treat them as results of the corrected code.

��ũ�� �ؼ����� 13F ��� ����ġ/��ī��Ʈ ����. �˸� �����̰� �ֹ� ����� ����.
���� 5���� ��ġ�� ����(valuation-engine)���� �����, ���� ����, �׽�Ʈ, ��ũ�÷�, ��ũ���� ���� ������.

## ��Ģ

- ���ڸ� ����ų� �������� �ʴ´�. �����Ͱ� ���ų� ������ ������ "��ȣ ����"���� �����Ѵ�.
- 13F�� �б⸻ �� �ִ� 45�� ���� ������. ��� �̺�Ʈ�� ������ �� ������ �� �ð�(observable_at)�� ���̰�, ���׽�Ʈ�� �� �ð� ���ķθ� �����Ѵ�.
- ��� ó��(confidential treatment)�� �����ٰ� ��������(13F-HR/A)�� ���߿� ������ ������ �������� ���� �ð��� ��μ� ���̴� ������ ����Ѵ�.

## ����

```
moatradar/edgar.py      EDGAR ���� (SEC_USER_AGENT �ʼ�, �ʴ� 5ȸ ����, ��õ� 3ȸ)
moatradar/parse.py      primary_doc.xml, ����ǥ XML �Ľ� (�ʼ� �ʵ� ������ ����)
moatradar/holdings.py   ���� �ջ�, ���� ���� ������, �ű�/����/����/û�� ���
moatradar/collect.py    ���� + ���� + ���� (���ô� �Һ��̶� ������ȣ ������ �� ���� ����)
moatradar/report.py     �������� ����: data/out/events.csv, positions.csv, warnings.json
moatradar/notify.py     �ڷ��׷�
data/filings/*.json     ���ú� ���� ���� (���� ��, �޷� ������ ����)
data/out/               ���� ���
```

## ������ ���� (�����Ⱑ �ڵ����� �ϴ� ��)

- primary_doc�� tableEntryTotal, tableValueTotal�� �Ľ� ���(�ټ�, �򰡾� ��)�� �ٸ��� �������� �ʰ� �ߴ�.
- ���غбⰡ EDGAR ��ϰ� �ٸ��� �ߴ�.
- ���������ε� �������/�ű��߰� ������ �� �Ǹ� �ߴ�.
- value ����: 2023-01-03 ���� �������� �޷�, �� ������ õ �޷�. �޷��� �����ؼ� ����.
- ���غб� 2013-06-30 ������ �ؽ�Ʈ �����̶� ���� ��� �ƴ�(XML ��ȯ�� 2013-05-20).

## �̺�Ʈ �÷��� (clean=False�� ��ȣ���� ����)

- SPLIT_SUSPECT: �ֽļ��� 1.8�� �̻� �ðų� 0.55�� ���Ϸ� �پ��µ� �򰡾��� ���� �״��. �׸���� ���ɼ�.
- PRICE_DISCONTINUITY: �Ͻ� �ְ��� ���� �б� ��� 20�� �ʰ� �Ǵ� 0.05�� �̸�.
- CUSIP_CHANGE_SUSPECT: ���� ����� �̸��� û��� �űԷ� ���ÿ� ����.
- VALUE_MISSING: �򰡾� 0�̶� �� �˻� �Ұ�.

���� �̷� �����ʹ� ���� �� �ٿ���. ������ �ǽɸ� ǥ���ϰ� ����� Ȯ���Ѵ�.
revised_later=True�� ���߿� ���÷� ������ �ٲ� �̺�Ʈ(��: ���� �б⿡ ��� ó���ƴ� ������ �ű�ó�� ������ ���).

## ����� ���� (�� ����� �����)

1. �� ����Ҹ� ����� �� ������ ��°�� �ø���. valuation-engine ����ҿ� ���� �ʴ´�.
2. Settings > Secrets and variables > Actions �� ��ũ�� 3��:
   - SEC_USER_AGENT: SEC�� �䱸�ϴ� �ĺ� ���ڿ�. �̸��� �̸��� ����. ��: `MoatRadar yourname you@example.com`
   - MOATRADAR_TG_TOKEN, MOATRADAR_TG_CHAT_ID: �ڷ��׷� �� ��ū�� ä�� ID (���� �� �����ص� ������ �˸� �׷��� ���� �δ� �� ����)
3. Actions �ǿ��� moatradar-collect �� ���� ����. ù ������ 2013�� ���� ���� �����ϰ� �˸��� �� ������(�ֱ� 10�� ���ø� �˸�).
4. ���� ���� 08:47 KST�� ����. �� ���ð� ���� ���� �˸��� ����, �����̳� ������ ������ ���� �˸��� �´�.

## ���� ����

```
pip install -r requirements-dev.txt
python -m pytest -q                      # �������� �׽�Ʈ
SEC_USER_AGENT="MoatRadar you@example.com" python -m moatradar run
python -m moatradar build                # ����� ���÷� CSV�� �����
```

�׽�Ʈ �Ƚ�ó�� ���� ��¥ �����ʹ�. ���� ��ũ�� ��ġ�� ù ���� �� EDGAR������ ���´�.

## ���� �ܰ�

2. ���׽�Ʈ: events.csv�� observable_at ���� �ŷ��� �ð� ���ķθ� ����. ���� ���� �ݿ�. ���� ������ ��ó Ȯ�� �ʿ�.
3. ������ ���� ����.

