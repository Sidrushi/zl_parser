import argparse
import asyncio
import logging
import json
import re
import random
import time
from urllib.parse import urljoin, urlparse
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
from bs4 import BeautifulSoup
import tqdm.asyncio # Для асинхронного tqdm

# --- Настройка логирования ---
def setup_logging(log_level_str: str):
    """Настраивает логирование в файл и консоль."""
    log_level = getattr(logging, log_level_str.upper(), logging.INFO)
    logging.basicConfig(
        level=log_level,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        handlers=[
            logging.FileHandler("parser.log", encoding='utf-8'),
            logging.StreamHandler()
        ]
    )

logger = logging.getLogger(__name__)

# --- Параметры по умолчанию ---
DEFAULT_BASE_URL = "https://search-result.zl.lv/Food%2C+sale/"
DEFAULT_LIMIT = 50
DEFAULT_DELAY_MIN = 1
DEFAULT_DELAY_MAX = 3
DEFAULT_RETRIES = 3
DEFAULT_OUTPUT_FILE = "data/output.jsonl"
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_USER_AGENT_ROTATION = False
DEFAULT_HEADLESS = True
DEFAULT_TIMEOUT = 30000  # 30 секунд

# --- Селекторы ---
SELECTOR_LIST_ITEM = 'div.list__item'
SELECTOR_LINK = 'a.list__gallery-item'
SELECTOR_PAGINATION_LINKS = 'ul.pagination a'
SELECTOR_TITLE = 'h1.article-header__title'
SELECTOR_DESCRIPTION = 'div.rich-text'
SELECTOR_LOCATION = 'div.brand-address[itemprop="address"]'
SELECTOR_CONTACTS = 'a[data-type="Tel"]'
SELECTOR_WORKING_HOURS = 'p.Mon, p.Tue, p.Wed, p.Thu, p.Fri, p.Sat, p.Sun'

# --- User-Agent для ротации ---
USER_AGENTS = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:89.0) Gecko/20100101 Firefox/89.0',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:89.0) Gecko/20100101 Firefox/89.0',
    'Mozilla/5.0 (X11; Linux x86_64; rv:89.0) Gecko/20100101 Firefox/89.0'
]

class ZLParser:
    """
    Асинхронный парсер для сайта zl.lv с использованием Playwright и BeautifulSoup.
    """

    def __init__(self, base_url: str, limit: int, delay_min: float, delay_max: float,
                 retries: int, output_file: str, headless: bool, timeout: int,
                 use_user_agent_rotation: bool):
        """
        Инициализирует парсер.

        Args:
            base_url (str): Базовый URL для поиска.
            limit (int): Максимальное количество объявлений для парсинга.
            delay_min (float): Минимальная задержка между запросами.
            delay_max (float): Максимальная задержка между запросами.
            retries (int): Количество попыток при ошибках.
            output_file (str): Путь к файлу для сохранения результатов (JSONL).
            headless (bool): Запускать ли браузер в headless режиме.
            timeout (int): Таймаут ожидания загрузки страницы (мс).
            use_user_agent_rotation (bool): Включить ли ротацию User-Agent.
        """
        self.base_url = base_url
        self.limit = limit
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.retries = retries
        self.output_file = output_file
        self.headless = headless
        self.timeout = timeout
        self.use_user_agent_rotation = use_user_agent_rotation
        self.browser = None
        self.context = None
        self.stats = {"processed": 0, "successful": 0, "failed": 0, "valid": 0, "invalid": 0}

    async def start(self):
        """Запускает браузер и контекст."""
        logger.info("Запуск браузера...")
        playwright = await async_playwright().start()
        self.browser = await playwright.chromium.launch(headless=self.headless)
        user_agent = random.choice(USER_AGENTS) if self.use_user_agent_rotation else None
        self.context = await self.browser.new_context(
            user_agent=user_agent,
            # proxy=PROXY, # Если нужно
        )
        logger.info("Браузер запущен.")

    async def stop(self):
        """Закрывает браузер."""
        if self.browser:
            await self.browser.close()
            logger.info("Браузер закрыт.")

    async def get_page_with_retry(self, page, url: str) -> bool:
        """
        Загружает страницу с повторными попытками.

        Args:
            page: Объект страницы Playwright.
            url (str): URL для загрузки.

        Returns:
            bool: True, если страница загружена успешно, иначе False.
        """
        last_exception = None
        for attempt in range(1, self.retries + 1):
            try:
                logger.debug(f"Попытка {attempt} загрузить {url}")
                ua = random.choice(USER_AGENTS) if self.use_user_agent_rotation else None
                if ua:
                    await page.set_extra_http_headers({"User-Agent": ua})
                await page.goto(url, timeout=self.timeout, wait_until="domcontentloaded")
                await page.wait_for_selector(SELECTOR_LIST_ITEM, timeout=self.timeout)
                logger.debug(f"Успешно загружена страница {url}")
                return True
            except PlaywrightTimeoutError as e:
                logger.warning(f"Таймаут при загрузке {url} на попытке {attempt}: {e}")
                last_exception = e
            except Exception as e:
                logger.warning(f"Ошибка при загрузке {url} на попытке {attempt}: {e}")
                last_exception = e
            if attempt < self.retries:
                delay = random.uniform(self.delay_min, self.delay_max)
                logger.debug(f"Ждем {delay:.2f} секунд перед повторной попыткой для {url}...")
                await asyncio.sleep(delay)
        logger.error(f"Не удалось загрузить {url} после {self.retries} попыток. Последняя ошибка: {last_exception}")
        return False

    async def parse_list_page(self, page) -> list[str]:
        """
        Парсит страницу списка и возвращает список URL объявлений.

        Args:
            page: Объект страницы Playwright.

        Returns:
            list[str]: Список URL объявлений.
        """
        urls = []
        try:
            await page.wait_for_selector(SELECTOR_LIST_ITEM, timeout=self.timeout)
            items = await page.query_selector_all(SELECTOR_LIST_ITEM)
            for item in items:
                link_element = await item.query_selector(SELECTOR_LINK)
                if link_element:
                    full_url = await link_element.get_attribute('href')
                    if full_url and 'landingpage.zl.lv' in full_url:
                        urls.append(full_url)
        except Exception as e:
            logger.error(f"Ошибка при парсинге списка объявлений: {e}")
        return urls

    async def get_total_pages(self, page) -> int:
        """
        Определяет количество страниц пагинации.

        Args:
            page: Объект страницы Playwright.

        Returns:
            int: Общее количество страниц.
        """
        try:
            await page.wait_for_selector(SELECTOR_PAGINATION_LINKS, timeout=self.timeout)
            pagination_links = await page.query_selector_all(SELECTOR_PAGINATION_LINKS)
            page_numbers = []
            for link in pagination_links:
                href = await link.get_attribute('href')
                if href:
                    match = re.search(r'\?p=(\d+)', href)
                    if match:
                        page_numbers.append(int(match.group(1)))

            if page_numbers:
                return max(page_numbers)
            else:
                items = await page.query_selector_all(SELECTOR_LIST_ITEM)
                if items:
                    logger.info("Не найдены ссылки пагинации, но есть объявления. Считаем, что это одна страница.")
                    return 1
                else:
                    logger.warning("Не найдено ни ссылок пагинации, ни объявлений.")
                    return 1
        except Exception as e:
            logger.error(f"Ошибка при определении количества страниц: {e}")
            return 1

    async def parse_ad_page(self, page, url: str, category: str) -> dict:
        """
        Парсит страницу отдельного объявления.

        Args:
            page: Объект страницы Playwright.
            url (str): URL объявления.
            category (str): Категория объявления.

        Returns:
            dict: Словарь с данными объявления.
        """
        try:
            success = await self.get_page_with_retry(page, url)
            if not success:
                return None

            # --- Извлечение данных ---
            soup = BeautifulSoup(await page.content(), 'html.parser') # Используем BS4 для парсинга после рендера

            title_element = soup.find('h1', class_='article-header__title')
            title = title_element.get_text(strip=True) if title_element else "N/A"

            description_element = soup.find('div', class_='rich-text')
            description = description_element.get_text(strip=True) if description_element else "N/A"

            location_element = soup.find('div', class_='brand-address', itemprop='address')
            location = location_element.get_text(strip=True) if location_element else "N/A"

            contact_elements = soup.find_all('a', {'data-type': 'Tel'})
            contact_info = [elem.get_text(strip=True) for elem in contact_elements if elem.get_text(strip=True)]

            images = [] # На этих страницах изображений, как правило, нет

            hours_elements = soup.find_all('p', class_=re.compile(r'(Sun|Mon|Tue|Wed|Thu|Fri|Sat)'))
            hours_list = [elem.get_text(strip=True) for elem in hours_elements if elem.get_text(strip=True)]

            ad_id_match = re.search(r'/([^/]+)/?$', url)
            ad_id = ad_id_match.group(1) if ad_id_match else "N/A"

            # Эти поля отсутствуют на страницах объявлений этого сайта
            price = "N/A"
            date = "N/A"

            data = {
                "title": title,
                "price": price,
                "description": description,
                "date": date,
                "location": location,
                "contact_info": contact_info,
                "images": images,
                "ad_id": ad_id,
                "url": url,
                "category": category,
                "extra_fields": {
                    "working_hours": hours_list
                }
            }
            return data
        except Exception as e:
            logger.error(f"Ошибка при парсинге объявления {url}: {e}")
            return None

    def validate_data(self, data: dict) -> bool:
        """
        Проверяет, являются ли данные валидными (например, есть ли заголовок и URL).

        Args:
            data (dict): Словарь с данными объявления.

        Returns:
            bool: True, если данные валидны, иначе False.
        """
        # Проверим наличие критических полей
        critical_fields = ['title', 'url']
        for field in critical_fields:
            if not data.get(field) or data[field] == "N/A":
                logger.warning(f"Объявление {data.get('ad_id', 'unknown')} не содержит критического поля '{field}' или оно равно 'N/A'. Помечено как невалидное.")
                return False
        return True

    async def run(self):
        """Запускает основной процесс парсинга."""
        logger.info(f"Начинаем парсинг с {self.base_url}, лимит: {self.limit}")
        await self.start()

        all_ads = []
        category = "Food, sale"
        processed_count = 0

        # --- Шаг 1: Определение количества страниц ---
        logger.info(f"Определяем количество страниц пагинации...")
        page_for_pagination = await self.context.new_page()
        await self.get_page_with_retry(page_for_pagination, self.base_url)
        total_pages = await self.get_total_pages(page_for_pagination)
        await page_for_pagination.close()
        logger.info(f"Обнаружено {total_pages} страниц пагинации.")

        # --- Шаг 2: Сбор ссылок на объявления ---
        all_ad_urls = []
        for p_num in range(1, total_pages + 1):
            page_url = f"{self.base_url}?p={p_num}"
            logger.info(f"Парсим список объявлений на странице {p_num}: {page_url}")
            page_for_list = await self.context.new_page()
            success = await self.get_page_with_retry(page_for_list, page_url)
            if success:
                urls = await self.parse_list_page(page_for_list)
                logger.info(f"  Найдено {len(urls)} объявлений на странице {p_num}")
                all_ad_urls.extend(urls)
            else:
                logger.error(f"  Не удалось получить список объявлений со страницы {p_num}")
            await page_for_list.close()

            # Проверяем лимит
            if len(all_ad_urls) >= self.limit:
                all_ad_urls = all_ad_urls[:self.limit]
                logger.info(f"Достигнут лимит по количеству объявлений ({self.limit}). Прекращаем сбор URL.")
                break

        logger.info(f"Всего найдено {len(all_ad_urls)} ссылок на объявления для парсинга.")

        # --- Шаг 3: Асинхронный парсинг страниц объявлений с прогресс-баром ---
        semaphore = asyncio.Semaphore(5) # Ограничиваем количество одновременных задач

        async def parse_ad_with_semaphore(url):
            async with semaphore:
                page_for_ad = await self.context.new_page()
                data = await self.parse_ad_page(page_for_ad, url, category)
                await page_for_ad.close()
                return data

        tasks = [parse_ad_with_semaphore(url) for url in all_ad_urls]
        results = await tqdm.asyncio.tqdm.gather(*tasks, desc="Парсинг объявлений", total=len(all_ad_urls))

        # --- Шаг 4: Валидация, подсчёт статистики и сохранение ---
        with open(self.output_file, 'w', encoding='utf-8') as f:
            for result in results:
                self.stats["processed"] += 1
                if isinstance(result, Exception):
                    logger.error(f"Ошибка в задаче парсинга объявления: {result}")
                    self.stats["failed"] += 1
                    continue
                elif result is not None:
                    # Валидация
                    is_valid = self.validate_data(result)
                    result["is_valid"] = is_valid
                    if is_valid:
                        self.stats["valid"] += 1
                    else:
                        self.stats["invalid"] += 1

                    # Сохранение
                    f.write(json.dumps(result, ensure_ascii=False) + '\n')
                    self.stats["successful"] += 1
                else:
                    self.stats["failed"] += 1

        await self.stop()

        logger.info(f"Парсинг завершён.")
        logger.info(f"Статистика: Всего обработано: {self.stats['processed']}, "
                    f"Успешно: {self.stats['successful']}, "
                    f"С ошибками: {self.stats['failed']}, "
                    f"Валидных: {self.stats['valid']}, "
                    f"Невалидных: {self.stats['invalid']}")
        logger.info(f"Результаты сохранены в {self.output_file}")


def main():
    """Основная точка входа с обработкой аргументов командной строки."""
    parser = argparse.ArgumentParser(description='Парсер сайта zl.lv.')
    parser.add_argument('--limit', '-l', type=int, default=DEFAULT_LIMIT,
                        help='Количество объявлений для парсинга (по умолчанию: 50)')
    parser.add_argument('--delay', '-d', type=float, default=DEFAULT_DELAY_MIN,
                        help='Средняя задержка между запросами в секундах (по умолчанию: 2). Используется как минимум, максимум = 2 * delay.')
    parser.add_argument('--retry', '-r', type=int, default=DEFAULT_RETRIES,
                        help='Количество повторных попыток при ошибке (по умолчанию: 3)')
    parser.add_argument('--output', '-o', type=str, default=DEFAULT_OUTPUT_FILE,
                        help='Путь к выходному файлу (по умолчанию: data/output.jsonl)')
    parser.add_argument('--log-level', type=str, default=DEFAULT_LOG_LEVEL,
                        help='Уровень логирования: DEBUG, INFO, WARNING, ERROR (по умолчанию: INFO)')
    parser.add_argument('--user-agent-rotation', action='store_true',
                        help='Включить ротацию User-Agent (опционально)')

    args = parser.parse_args()

    # Вычисляем min/max задержки
    delay_min = args.delay
    delay_max = 2 * args.delay

    # Настройка логирования
    setup_logging(args.log_level)

    # Создание и запуск парсера
    zl_parser = ZLParser(
        base_url=DEFAULT_BASE_URL,
        limit=args.limit,
        delay_min=delay_min,
        delay_max=delay_max,
        retries=args.retry,
        output_file=args.output,
        headless=DEFAULT_HEADLESS,
        timeout=DEFAULT_TIMEOUT,
        use_user_agent_rotation=args.user_agent_rotation
    )

    asyncio.run(zl_parser.run())


if __name__ == "__main__":
    main()