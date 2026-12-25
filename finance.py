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


def ledger(end,org,token,start=None):
    start = start or end.replace(day=1)
    body = {'reportType':'TRANSACTIONS', 'filters':[
        {'name':'DateTime.DateTyped','filterType':'DateRange','periodType':'CUSTOM',
         'from':start.isoformat(),'to':end.isoformat(),'includeLow':True,'includeHigh':True},
        {'name':'Organization','filterType':'IncludeValues','values':['Coffee Club']}],
        'groupByRowFields':['Organization','Account.Name','TransactionType'],
        'aggregateFields':['Sum.Incoming','Sum.Outgoing'],'buildSummary':False}
    try:
        rows = rows_of(api(IIKO+'/api/reporting/v1/olap/get',body,token,stage='ledger'))
    except RuntimeError as err:
        code = re.search(r'HTTP \d+',str(err))
        return 'Проводки iiko недоступны · '+(code[0] if code else 'сбой соединения')
    lines = [f'Проводки Coffee Club · {start:%d.%m}–{end:%d.%m.%Y}']
    if not rows:
        return lines[0] + '\nПо фильтру организации нет данных. Расходы не подтверждены.'
    for r in rows:
        if str(r.get('Organization')).strip()!='Coffee Club':
            continue
        name = str(r.get('Account.Name') or '')
        t = str(r.get('TransactionType') or 'без типа')
        if not re.search(r'write.?off|salary|payroll|wage|списан|зарплат|начислен',t,re.I) and not re.search(r'списан|порч|питан|персонал|недостач|заработн|зарплат|оплат. труда|фот\b|оклад|трудозатрат|salary|wage|write.off|потер|сотрудник|преми',name,re.I):
            continue
        inc = money(numeric(r,'Sum.Incoming')) if r.get('Sum.Incoming') is not None else '—'
        out = money(numeric(r,'Sum.Outgoing')) if r.get('Sum.Outgoing') is not None else '—'
        lines.append(f'{name[:65]} · {t[:50]} · приход {inc} · расход {out}')
    if len(lines)==1:
        lines.append('Не найдены отдельные проводки ФОТ или списаний. Суммы не подтверждены.')
    if not any(re.search('зарплат|оплат. труда|заработн|оклад|payroll|salary|wage',l,re.I) for l in lines):
        lines.append('Начисления зарплаты не подтверждены. ФОТ не рассчитан.')
    lines.append('Обороты по выбранным счетам. Не суммируй обе стороны проводок. Выплата не равна начислению.')
    return '\n'.join(lines)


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
    if cmd=='/ledger':
        return ledger(end,org,token)
    start = end.replace(day=1) if cmd in ('/finmonth','/margins') else end
    return margin_report(start,end,org,token,cmd=='/margins')

