import logging
import pandas as pd
import requests
from io import StringIO
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, ContextTypes
import asyncio
import sys

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

# 🔗 Прямая ссылка на CSV из опубликованной Google Таблицы
CSV_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vRo4wnLDPymjF9pR6Jhtn6VixV-mXL-1WFKVzxQhd59NkdCv3WO6Ou1D_Z_3UXlkR0mUDX6IS1WB0gc/pub?output=csv"

# Глобальные переменные
PARTS_DB = {}  # ключ: lower_code → (original_code, name, Y)
user_states = {}

# --- Загрузка данных из Google Таблицы ---
def load_csv_from_sheets():
    try:
        response = requests.get(CSV_URL, timeout=20)
        response.raise_for_status()

        content = response.text.strip()
        if "DOCTYPE html" in content or "<html" in content[:100]:
            logging.error("Ошибка: Получена HTML-страница. Проверьте ссылку.")
            return {}

        df = pd.read_csv(StringIO(content), dtype=str, engine='python', on_bad_lines='skip')

        if df.shape[1] < 4:
            logging.warning(f"Таблица имеет только {df.shape[1]} столбцов. Ожидается минимум 4.")
            return {}

        data = {}
        for _, row in df.iterrows():
            original_code = str(row.iloc[0]).strip()
            if original_code.lower() in ['код', 'code', '', 'nan']:
                continue

            code_key = original_code.lower()  # Для поиска — в нижнем регистре
            part_name = str(row.iloc[1])
            if part_name == 'nan':
                part_name = "Без названия"

            try:
                Y_str = str(row.iloc[3]).strip().replace(',', '.')
                Y = float(Y_str) if Y_str not in ['', 'nan'] else 0.0
            except (ValueError, TypeError):
                Y = 0.0
                logging.info(f"Y не число для кода {original_code}, установлено 0.0")

            data[code_key] = (original_code, part_name, Y)

        logging.info(f"✅ Успешно загружено {len(data)} записей.")
        return data

    except Exception as e:
        logging.error(f"Ошибка при загрузке CSV: {e}")
        return {}


# --- Округление до ближайшего десятка ---
def round_to_nearest_10(value):
    return round(value / 10) * 10


# --- Вычисление Z по X ---
def calculate_Z(X):
    if X < 0.2:
        return X * 6
    elif 0.2 < X <= 2:
        return X * (((X - 0.2) * (-3.75)) + 6)
    elif 2 < X <= 5:
        return X * (((X - 2) * (-0.5 / 3)) + 3)
    elif 5 < X <= 50:
        return X * (((X - 5) * (-0.2 / 45)) + 2.5)
    elif 50 < X <= 100:
        return X * (((X - 50) * (-0.75 / 50)) + 2.3)
    elif 100 < X <= 400:
        return X * (((X - 100) * (-0.35 / 300)) + 1.55)
    elif 400 < X <= 1000:
        return X * (((X - 400) * (-0.1 / 600)) + 1.2)
    elif X > 1000:
        return X * 1.1
    else:
        return X * 6  # X == 0.2


# --- Команда /start ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user_states[user_id] = 'waiting_for_code'
    await update.message.reply_text("Привет! Введите код запчасти:")


# --- Обработка кода ---
async def handle_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_states.get(user_id) != 'waiting_for_code':
        return

    input_code = update.message.text.strip()
    if not input_code:
        await update.message.reply_text("Код не может быть пустым.")
        return

    input_code_lower = input_code.lower()

    # 1. Попробуем точное совпадение
    if input_code_lower in PARTS_DB:
        original_code, part_name, Y = PARTS_DB[input_code_lower]
        found_code = original_code
        search_method = "exact"
    else:
        # 2. Пробуем изменить 8-й символ (индекс 7) на +1..+9
        found_code = None
        original_code = None
        part_name = None
        Y = 0.0

        for delta in range(1, 10):  # +1 до +9
            if len(input_code) < 8:
                continue

            try:
                eighth_char = input_code[7]

                if eighth_char.isdigit():
                    new_digit = (int(eighth_char) + delta) % 10
                    modified_input = input_code[:7] + str(new_digit) + input_code[8:]
                elif eighth_char.isalpha():
                    base = 'A' if eighth_char.isupper() else 'a'
                    char_index = ord(eighth_char.upper()) - ord('A')
                    new_char_index = (char_index + delta) % 26
                    new_char = chr(ord('A') + new_char_index)
                    modified_input = input_code[:7] + new_char + input_code[8:]
                else:
                    continue  # Не цифра и не буква

                if modified_input.lower() in PARTS_DB:
                    original_code, part_name, Y = PARTS_DB[modified_input.lower()]
                    found_code = original_code
                    break
            except:
                continue

        if not found_code:
            await update.message.reply_text(f"❌ Код '{input_code}' и ближайшие варианты не найдены.")
            return

    # Вычисляем I
    X = Y * 0.8
    Z = calculate_Z(X)
    I = Z * 126
    I_rounded = int(round_to_nearest_10(I))

    # Формируем ответ
    if input_code_lower == found_code.lower():
        result_text = f"🔖 {part_name}\n💰 {I_rounded} Рублей"
    else:
        result_text = (
            f"🔍 Запрошен: {input_code}\n"
            f"✅ Найдено по коду: {found_code}\n"
            f"🔖 {part_name}\n"
            f"💰 {I_rounded} Рублей"
        )

    await update.message.reply_text(result_text)


# --- Запуск бота ---
async def main():
    global PARTS_DB
    print("🔄 Загрузка данных из Google Таблицы...")
    PARTS_DB = load_csv_from_sheets()

    if not PARTS_DB:
        logging.critical("❌ Не удалось загрузить данные. Проверьте таблицу и ссылку.")
        return

    # ✅ Твой токен
    TOKEN = "7762902946:AAHCOWiCkVOFcl2KXT56Xy8--fWMFjH2teU"

    app = ApplicationBuilder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_code))

    print("✅ Бот запущен. Готов к работе!")

    # Ручной запуск для совместимости с Python 3.12+
    await app.initialize()
    await app.start()
    await app.updater.start_polling()

    try:
        while True:
            await asyncio.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        print("\n🛑 Остановка бота...")
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


# --- Запуск ---
if __name__ == '__main__':
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(main())
    except RuntimeError as e:
        if 'Event loop is already running' in str(e):
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.run_until_complete(main())
        else:
            raise