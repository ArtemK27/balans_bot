from io import BytesIO
import telebot
import sqlite3
import re
import json
from datetime import datetime
from config import TOKEN
from config import DB_NAME
from pprint import pprint

bot = telebot.TeleBot(TOKEN)

def main():
    db_init()
    print('Бот запущен!')
    bot.infinity_polling()

@bot.message_handler(commands=['help'])
def msg_help(message):
    bot.send_message(
        message.chat.id,
        'Привет!\n' + \
        'Я помогу вам посчитать расходы за поездку (у меня должны быть права админа в группе).\n' + \
        'Вы можете управлять мной, отправля следующие команды:\n\n' + \
        '<b>Поездки</b>\n' + \
        '/start - начать поезду\n' + \
        '/end - завершить поездку\n' + \
        '/join &lt;число&gt; - присоединиться к поездке с оплатой за &lt;число&gt; человек\n' + \
        '/leave - покинуть поездку\n' + \
        '/a &lt;сумма&gt; &lt;описание&gt; - добавить покупку\n' + \
        '/ad &lt;сумма&gt; &lt;описание&gt; - добавить покупку с нестандартным распределением долей\n' + \
        '/status - показать статус поездки',
        parse_mode='HTML'
    )

# начать поездку
@bot.message_handler(commands=['start'])
def msg_start(message):
    trip = db_assoc('SELECT * FROM trips WHERE chat_id=? AND active=1', (message.chat.id,))
    if trip:
        bot.send_message(message.chat.id, f'Сперва закройте активную поездку "{trip[0]['name']}"')
    else:
        bot.send_message(message.chat.id, 'Введите наименование поездки:')
        bot.register_next_step_handler(message, save_start_name)

# сохранить имя поездки
def save_start_name(message):
    db_query('INSERT INTO trips (chat_id, name, owner, active, start_date) VALUES (?, ?, ? ,?, unixepoch())', \
        (message.chat.id, message.text, message.from_user.id, True))
    bot.send_message(message.chat.id, f'Поездка "{message.text}" создана')

# закончить поездку
@bot.message_handler(commands=['end'])
def msg_end(message):
    trip = db_assoc('SELECT * FROM trips WHERE chat_id=? AND active=1', (message.chat.id,))
    if trip:
        if trip[0]['owner'] == message.from_user.id:
            bot.send_message(message.chat.id, 'Точно хотите завершить поездку?  y/n')
            bot.register_next_step_handler(message, verify_trip_end, trip)
        else:
            owner = bot.get_chat_member(message.chat.id, trip[0]['owner'])
            bot.send_message(message.chat.id, f'Только владелец ({owner.user.first_name}) может закрыть поездку')
    else:
        bot.send_message(message.chat.id, 'Активные поездки отсутствуют')


def verify_answer(answer):
    yes = ["yes", "y", "да", "д", "+"]
    if answer in yes:
        return True
    return False


def verify_trip_end(message, trip):
    answer = message.text.lower()
    if verify_answer(answer):
        db_query('UPDATE trips SET active=0, end_date=unixepoch() WHERE id=?', (trip[0]['id'],))
        bot.send_message(message.chat.id, f'Поездка "{trip[0]['name']}" завершена')
        return
    bot.send_message(message.chat.id, '⛔ Завершение отменено')


def verify_leave(message, trip, member):
    answer = message.text.lower()
    if verify_answer(answer):
        db_query('UPDATE members SET end_date=unixepoch() WHERE id=?', (member[0]['id'],))
        bot.send_message(message.chat.id, f'Вы удалены из поездки "{trip[0]['name']}"')
        return
    bot.send_message(message.chat.id, '⛔ Выход отменен')


# покинуть поездку
@bot.message_handler(commands=['leave'])
def msg_leave(message):
    trip = db_assoc('SELECT * FROM trips WHERE chat_id=? AND active=1', (message.chat.id,))
    if trip:
        member = db_assoc('SELECT * FROM members WHERE chat_id=? AND trip_id=? AND user_id=? AND end_date>unixepoch()',
                          (message.chat.id, trip[0]['id'], message.from_user.id))
        if member:
            bot.send_message(message.chat.id, 'Точно хотите выйти из поездки?  y/n')
            bot.register_next_step_handler(message, verify_leave, trip, member)
        else:
            bot.send_message(message.chat.id, f'Вы отсутствуете в поездке "{trip[0]['name']}", удаление невозможно')
    else:
        bot.send_message(message.chat.id, 'Активные поездки отсутствуют')


# присоединиться к поездке
@bot.message_handler(commands=['join'])
def msg_join(message):
    trip = db_assoc('SELECT * FROM trips WHERE chat_id=? AND active=1', (message.chat.id,))
    if trip:
        member = db_assoc('SELECT * FROM members WHERE chat_id=? AND trip_id=? AND user_id=? AND end_date>unixepoch()', (message.chat.id, trip[0]['id'], message.from_user.id))
        if member:
            bot.send_message(message.chat.id, f'Вы уже добавлены в поездку "{trip[0]['name']}" с оплатой за {member[0]['persons']} человек')
        else:
            parts = re.split(r'\s+', message.text, maxsplit=1)
            if len(parts) < 2:
                bot.send_message(message.chat.id, f'Укажите число человек, за которое будет производиться оплата')
            elif parts[1].isdigit() and int(parts[1])>0:
                db_query('INSERT INTO members (chat_id, trip_id, user_id, name, persons, start_date, end_date) VALUES (?, ?, ?, ?, ?, unixepoch(), unixepoch("9999-12-31"))',
                    (message.chat.id, trip[0]['id'], message.from_user.id, message.from_user.first_name, parts[1]))
                bot.send_message(message.chat.id, f'Вы добавлены в поездку "{trip[0]['name']}", c числом человек {parts[1]}')
            else:
                bot.send_message(message.chat.id, f'Неверно указано число человек, за которое будет производиться оплата: ' + parts[1])
    else:
        bot.send_message(message.chat.id, 'Активные поездки отсутствуют')


# добавить покупку (русская и английская a)
@bot.message_handler(commands=['a', 'а'])
def msg_add(message):
    spend = check_befor_add(message)
    if spend:
        res = db_query('INSERT INTO spendings (chat_id, trip_id, user_id, date, sum, description) VALUES (?, ?, ?, unixepoch(), ?, ?) ', \
            (spend["chat_id"], spend["trip_id"], spend["user_id"], spend["sum"], spend["description"]))
        if res: 
            bot.set_message_reaction(message.chat.id, message.message_id, [telebot.types.ReactionTypeEmoji('👍')])


# добавить покупку с нестандартным распределением
@bot.message_handler(commands=['ad'])
def msg_add_with_distribution(message):
    spend = check_befor_add(message)
    if spend:
        members = db_assoc('SELECT * FROM members WHERE chat_id=? AND trip_id=? AND end_date>unixepoch() ORDER BY user_id', 
            (spend["chat_id"], spend["trip_id"]))
        member_names = ', '.join([m["name"] for m in members])
        spend["distribution"] = [{"user_id": m["user_id"], "name":m["name"]} for m in members]
        bot.send_message(message.chat.id, f'Введите доли участников поездки в следующем порядке:\n{member_names}')
        bot.register_next_step_handler(message, save_spending, spend)

# сохранение покупки с нестандартным распределением
def save_spending(message, spend):

    if message.text.lower() in ['отмена', 'stop', '/stop', 'cancel']:
        bot.send_message(message.chat.id, '⛔ Ввод отменен')
        return
    
    persons_list = re.split(r'[\s,;]+', message.text)
    count = len(spend['distribution'])
    if len(persons_list) != count:
        str = decl(count, ['долю', 'доли', 'долей'])
        bot.send_message(message.chat.id, f'⛔ Ошибка добавления покупки. Введите {count} {str} через запятую или пробел или наберите команду отмена')
        bot.register_next_step_handler(message, save_spending, spend)
    else:   
        for i in range(count): 
            if not persons_list[i].isdigit():
                bot.send_message(message.chat.id, f'⛔ Ошибка добавления покупки. Неверно указана доля для {spend['distribution'][i]["name"]}: {persons_list[i]}. Повторите ввод или наберите команду отмена')
                bot.register_next_step_handler(message, save_spending, spend)
                return
            spend['distribution'][i]['persons'] = int(persons_list[i])
        res = db_query('INSERT INTO spendings (chat_id, trip_id, user_id, date, sum, description, distribution) VALUES (?, ?, ?, unixepoch(), ?, ?, ?) ', \
            (spend["chat_id"], spend["trip_id"], spend["user_id"], spend["sum"], spend["description"], json.dumps(spend["distribution"], ensure_ascii=False)))
        if res: 
            bot.set_message_reaction(message.chat.id, message.message_id, [telebot.types.ReactionTypeEmoji('👍')])

# проверка данных перед добавлением покупки
def check_befor_add(message):
    trip = db_assoc('SELECT * FROM trips WHERE chat_id=? AND active=1', (message.chat.id,))
    if trip:
        member = db_assoc('SELECT * FROM members WHERE chat_id=? AND trip_id=? AND user_id=? AND end_date>unixepoch()', (message.chat.id, trip[0]['id'], message.from_user.id))
        if member:
            parts = re.split(r'\s+', message.text, maxsplit=2)
            if len(parts) < 3:
                bot.send_message(message.chat.id, f'⛔ Ошибка добавления покупки. Укажите сумму и описание')
            else:
                try:
                    sum = float(parts[1])
                    return {
                        "chat_id":     message.chat.id,
                        "trip_id":     trip[0]['id'],
                        "user_id":     message.from_user.id,
                        "sum":         sum,
                        "description": parts[2]
                    }
                except ValueError:
                    bot.send_message(message.chat.id, f'⛔ Ошибка добавления покупки. Строка "{parts[1]}" не является суммой')
        else:
            bot.send_message(message.chat.id, f'Вы отсутствуете в поездке "{trip[0]['name']}", добавление покупки невозможно')
    else:
        bot.send_message(message.chat.id, 'Активные поездки отсутствуют')
    return None


# статус поездки
@bot.message_handler(commands=['status'])
def msg_status(message):
    trip = db_assoc('SELECT * FROM trips WHERE chat_id=? AND active=1', (message.chat.id,))
    if trip:
        status = f'Поездка "{trip[0]['name']}"\n'
        balans = calc_balans(message.chat.id, trip[0]['id'])
        if balans["members"]:
            status += "Баланс:\n"
            for user_id in balans["members"]: 
                u = balans["members"][user_id]
                status += f'\t{u["name"]}({u["persons"]}): {int(u["balans"])}\n'
            status += 'Отрицательная сумма означает, что человек должен'
        else:
            status += 'Участники отсутствуют\n'
        
        bot.send_message(message.chat.id, status)
    else:
        bot.send_message(message.chat.id, 'Активные поездки отсутствуют')


# подробный отчет по поездке
@bot.message_handler(commands=['balans'])
def msg_balans(message):
    trip = db_assoc('SELECT * FROM trips WHERE chat_id=? AND active=1', (message.chat.id,))
    if trip:
        trip = trip[0]
        balans = calc_balans(message.chat.id, trip['id'])
        
        if not balans["members"]:
            bot.send_message(message.chat.id, 'Участники отсутствуют')
            return

        debits = {}
        kredits = {}
        html = """<html>
        <head>
            <meta charset="utf-8">
            <title>Отчёт о поездке</title>
            <style>
                body {
                    font-family: 'Roboto', Arial, sans-serif;
                    background: #fafafa;
                    padding: 20px;
                }
                table {
                    box-shadow: 0 2px 4px rgba(0, 0, 0, 0.1);
                    background: white;
                    border-radius: 10px;
                    border-spacing: 0;
                    border: 0;
                    overflow: hidden;
                }
                caption {
                    caption-side: top;
                    text-align: center;
                    padding: 10px 0;
                    font-size: 20px;
                    font-weight: 700;
                }
                th {
                    background: #6f86d1;
                    color: white;
                    font-weight: 700;
                    text-align: center;
                    padding: 12px 8px;
                    border-right: 1px solid rgba(255, 255, 255, 0.5);
                    border-bottom: 1px solid rgba(255, 255, 255, 0.5);
                }
                tr:first-child th:first-child {
                    border-top-left-radius: 10px;
                }
                tr:first-child th:last-child {
                    border-top-right-radius: 10px;
                }
                th:last-child {
                    border-right: none;
                }
                td {
                    padding: 10px 8px;
                    border-bottom: 1px solid #c0c0c0;
                    border-right: 1px solid #c0c0c0;
                    text-align: right;
                }
                tr:last-child td {
                    border-bottom: none;
                }
                tr:hover {
                    background: #f5f5f5;
                }
                td:first-child,
                td:nth-child(2) {
                    text-align: left;
                }
                th.negative {
                    color: #ffbcbc !important;
                }
            </style>
        </head>
        <body>"""
        html += f"<h2>Отчет о поездке '{trip['name']}'</h2>"
        html += f'<table border="1"><tr><th rowspan="3">Дата операции</th><th rowspan="3">Описание</th>'
        html += f'<th colspan="{len(balans["members"])}">Потратили</th><th colspan="{len(balans["members"])*2}">Распределение</th></tr><tr>'
        str1 = ''
        str2 = ''
        for user_id in balans["members"]:
            u = balans["members"][user_id]
            str1 += f'<th rowspan="2">{u['name']}</th>'
            str2 += f'<th colspan="2">{u['name']}</th>'
            debits[user_id] = 0
            kredits[user_id] = 0            
        html += f'{str1}{str2}</tr><tr>' + '<th>Человек</th><th>Сумма</th>'*len(balans["members"]) + '</tr>'

        for row in balans['spendings']:
            html += f"<tr><td>{row['date']}</td><td>{row['description']}</td>"
            str1 = ''
            str2 = ''
            for user_id in balans["members"]:
                if user_id == row['user_id']:
                    str1 += f'<td>{row['debit']:.2f}</td>'
                    debits[user_id] += row['debit']
                else:
                    str1 += f'<td></td>'
                str2 += f'<td>{row['kredits'][user_id]['persons']:.2f}</td><td>{row['kredits'][user_id]['kredit']:.2f}</td>'
                kredits[user_id] += row['kredits'][user_id]['kredit']
            html += f'{str1}{str2}</tr>'
        
        str1 = ''
        str2 = ''
        str3 = ''
        for user_id in balans["members"]:
            str1 += f'<th>{debits[user_id]:.2f}</th>'
            str2 += f'<th></th><th>{kredits[user_id]:.2f}</th>'
            str3 += f'<th>{balans["members"][user_id]['balans']:.2f}</th>'
        html += f'<tr><th colspan=2>Итого</td>{str1}{str2}</tr>'
        html += f'<tr><th colspan=2>Баланс (с минусом должники)</td>{str3}<th colspan={len(balans["members"])*2}></th></tr>'
        html += f'</table>'
        
        file = BytesIO()
        file.write(html.encode('utf-8'))  # Записываем HTML-код
        file.seek(0)

        bot.send_document(message.chat.id, file, caption="Ваш баланс", visible_file_name="balans.html")

        file.close()

    else:
        bot.send_message(message.chat.id, 'Активные поездки отсутствуют')

# рассчет баланса
def calc_balans(chat_id:int, trip_id:int) -> dict :
    res = dict()
    res['members'] = dict()
    res['spendings'] = list()
    members = db_assoc('SELECT DISTINCT user_id, name, persons FROM members WHERE chat_id=? AND trip_id=? ORDER BY user_id, start_date', (chat_id, trip_id))
    if members:
        for member in members:
            res['members'][member['user_id']] = {
                "id": member['user_id'],
                "name": member['name'],
                "persons": member['persons'],
                "balans": 0.0
            }

    spends = db_assoc('SELECT * FROM spendings WHERE chat_id=? AND trip_id=? ORDER BY date', (chat_id, trip_id))
    if spends:
        for spend in spends:
            s = {
                    "user_id": spend['user_id'],
                    "date": datetime.fromtimestamp(spend['date']).strftime("%d.%m.%Y %H:%M"),
                    "debit": spend['sum'],
                    "description": spend['description'],
                    "kredits": dict(),
                    "parts_count": 0,
            }
            res['members'][spend["user_id"]]["balans"] += spend["sum"]
            if spend['distribution']:
                members = json.loads(spend['distribution'])
                if members:
                    for member in members:
                        s["kredits"][member["user_id"]] = {"user_id": member["user_id"], "persons": member["persons"], "kredit": 0.0}
                        s["parts_count"] += member["persons"]
            else:
                members = db_assoc('SELECT * FROM members WHERE chat_id=? AND trip_id=? AND ? BETWEEN start_date AND end_date', (chat_id, trip_id, spend['date']))
                if members:
                    for member in members:
                        s["kredits"][member["user_id"]] = {"user_id": member["user_id"], "persons": member["persons"], "kredit": 0.0}
                        s["parts_count"] += member["persons"]
            for user_id in s["kredits"]:
                s["kredits"][user_id]["kredit"] = s["debit"] / s["parts_count"] * s["kredits"][user_id]["persons"]
                res["members"][user_id]["balans"] -= s["kredits"][user_id]["kredit"]
                        
            res['spendings'].append(s)
    return res


@bot.edited_message_handler(func=lambda message: True)
def warn_edit_message(message):
    if message.text[0] == '/': bot.reply_to(message, 'Отредактированные сообщения не обрабатываются')

# склонение слов после числительного
def decl(number: int, titles: list):
    cases = [ 2, 0, 1, 1, 1, 2 ]
    if 4 < number % 100 < 20:
        idx = 2
    elif number % 10 < 5:
        idx = cases[number % 10]
    else:
        idx = cases[5]
    return titles[idx]

def db_init():
    """ Подключение к базе данных """
    
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS trips (
            id INTEGER PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            owner INTEGER NOT NULL,
            active INTEGER NOT NULL,
            start_date INTEGER NULL,
            end_date INTEGER NULL
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS chat_id ON trips (chat_id)')
    
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS members (
            id INTEGER PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            trip_id INTEGRE NOT NULL,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            persons REAL NOT NULL,
            start_date INTEGER NULL,
            end_date INTEGER NULL
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS chat_id ON members (chat_id, trip_id)')
        
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS spendings (
            id INTEGER PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            trip_id INTEGRE NOT NULL,
            user_id INTEGER NOT NULL,
            date INTEGER NULL,
            sum REAL NOT NULL,
            description TEXT NOT NULL,
            distribution TEXT NULL
        )
    ''')
    cursor.execute('CREATE INDEX IF NOT EXISTS chat_id ON spendings (chat_id, trip_id)')
        
    conn.commit()
    cursor.close()
    conn.close()

def db_assoc(sql:str, param:tuple=()) -> list:
    """ Выполнить запрос """
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute(sql, param)
    res = cursor.fetchall()
    cursor.close()
    conn.close()
    return res
        
def db_query(sql:str, param:tuple=()) -> int:
    """ Выполнить запрос, возвращает число обработанных записей """
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute(sql, param)
    row_count = cursor.rowcount
    conn.commit()
    conn.close()
    return row_count

    
vars = dict()
main()