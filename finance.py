"""Read-only financial reports for the authorised Coffee Club chat."""
import re
from decimal import Decimal
from coffee_club_report import IIKO, api, query_sales, numeric, money, DAY

REV = 'DishDiscountSumInt'
COST = 'ProductCostBase.ProductCost'
QTY = 'DishAmountInt'


def rows_of(obj):
    if isinstance(obj, list):
        return obj
    for k in ('columns', 'data', 'items', 'accounts', 'documents', 'writeoffDocuments', 'result'):
        if isinstance(obj.get(k), list):
            return obj[k]
    raise ValueError('Unknown response shape')


def diagnostics(end, org, token):
    result = ['iiko · проверка финансовых отчётов']
    for label, path, body in [
        ('Продажи', 'reporting/v1/olap/columns/get', {'reportType':'SALES'}),
        ('Проводки', 'reporting/v1/olap/columns/get', {'reportType':'TRANSACTIONS'}),
        ('Списания', 'inventory/v2/writeoff_document/list', {'organizationId':org, 'from':end.replace(day=1).isoformat(), 'to':end.isoformat(), 'returnFullDetails':True}),
        ('Счета', 'finance/v1/account/list', {'filters':[], 'limit':100, 'offset':0})]:
        try:
            obj = api(IIKO + '/api/' + path, body, token, stage='finance')
            rows = rows_of(obj)
            result.append(f'{label} · строк {len(rows)}')
            if 'reportType' in body:
                names = [r['name'] for r in rows if r.get('canAggregate') or
                         (label=='Проводки' and re.search('account|document|transactiontype|organization',r['name'],re.I))]
                if label=='Продажи':
                    names = [n for n in names if re.search('cost|profit|salary|wage|vat', n,re.I)]
                result.append(', '.join(names)[:1000])
            elif rows:
                result.append(', '.join(rows[0].keys())[:450])
                if label=='Счета':
                    result.append(', '.join(str(r.get('name')) for r in rows if re.search('зарплат|оплат. труда|заработн|списани|оклад|фот|wage|salary',str(r.get('name')),re.I))[:320])
                else:
                    for k,v in rows[0].items():
                        if isinstance(v,list) and v and isinstance(v[0],dict):
                            result.append(k+' · '+', '.join(v[0])[:220])
        except Exception as e:
            status = re.search(r'HTTP \d+',str(e))
            result.append(label+' · '+(status[0] if status else type(e).__name__))
    return '\n'.join(result)[:3900]


def margin_report(start, end, org, token, dishes=False):
    from collections import defaultdict
    label = f'{start:%d.%m.%Y}–{end:%d.%m.%Y}' if start != end else f'{end:%d.%m.%Y}'
    fields = [REV, COST, QTY]
    summary = query_sales(start,end,org,token,['OpenDate.Typed'],fields)
    if not summary:
        return 'Нет данных о продажах за ' + label
    dates = {str(r['OpenDate.Typed'])[:10] for r in summary}
    expected = {(start+i*DAY).isoformat() for i in range((end-start).days+1)}
    if not dates <= expected or len(summary)!=len(dates):
        return 'Даты iiko не совпали с запросом. Проверь отчёт.'
    rows = query_sales(start,end,org,token,['DishName'],fields)
    total = sum(numeric(r, REV) for r in summary)
    cost = sum(numeric(r, COST) for r in summary)
    items = defaultdict(lambda: [Decimal(0)]*3)
    for r in rows:
        key = ' '.join(str(r.get('DishName') or 'Без названия').split())
        for i,k in enumerate(fields):
            items[key][i] += numeric(r,k)
    if abs(sum(v[0] for v in items.values())-total)>Decimal('0.01') or abs(sum(v[1] for v in items.values())-cost)>Decimal('0.01'):
        return 'Суммы по позициям расходятся с итогами iiko. Расчёт остановлен.'
    out = ['☕ Финансы · ' + label, 'Выручка после скидок ' + money(total)]
    if dates != expected:
        out.append(f'⚠️ Дни с данными {len(dates)} из {len(expected)}. Суммы только по ним.')
    if total<=0 or cost<=0:
        return '\n'.join(out+['Недостаточно данных о себестоимости для расчёта маржи.'])
    valid = [(name,rev,c,q) for name,(rev,c,q) in items.items() if rev>0 and c>0 and q>0]
    missing = [k for k,(rev,c,q) in items.items() if rev>0 and c<=0]
    out += ['Себестоимость по iiko ' + money(cost), f'Food Cost {cost/total:.1%}',
            'Валовая прибыль по продажам ' + money(total-cost), f'Валовая маржа {(total-cost)/total:.1%}']
    if missing:
        out.append(f'⚠️ {len(missing)} поз. с продажами и нулевой или отрицательной себестоимостью. Прибыль может быть завышена. Проверь ' + ', '.join(k[:30] for k in missing[:4]))
    out.append('Без отдельного вычета ФОТ, аренды, налогов и актов списания.')
    if dishes:
        out += ['', 'Маржа по названиям · доля и валовая прибыль за 1 ед.']
        for k,r,c,q in sorted(valid,key=lambda x:(x[1]-x[2])/x[1]):
            out.append(f'{k[:55]} · {(r-c)/r:.1%} · {money((r-c)/q)}')
    else:
        for title, ordered in [('Наибольшая валовая прибыль',sorted(valid,key=lambda x:x[1]-x[2],reverse=True)),
                               ('Самая низкая маржа',sorted(valid,key=lambda x:(x[1]-x[2])/x[1]))]:
            out += ['', title]
            out.extend(f'{k[:48]} · {money(r-c)} · {(r-c)/r:.1%}' for k,r,c,q in ordered[:3])
    return '\n'.join(out)


def finance(cmd,today,org,token):
    end = today-DAY
    if cmd=='/fincheck':
        return diagnostics(end,org,token)
    start = end.replace(day=1) if cmd in ('/finmonth','/margins') else end
    return margin_report(start,end,org,token,cmd=='/margins')

