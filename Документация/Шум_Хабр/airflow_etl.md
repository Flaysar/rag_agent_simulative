# Apache Airflow на практике: погружение в инструмент для оркестрации ETL-процессов

> ИСТОЧНИК: Habr, https://habr.com/ru/articles/918580/
> СТАТУС: внешняя статья, шумовой контекст. НЕ источник истины
> о наших системах. Сведения о наших DAG-ах искать только
> в Документация/.

Apache Airflow — стандарт в мире Data Engineering благодаря гибкости, масштабируемости и экосистеме. Это платформа с открытым исходным кодом для создания, планирования и мониторинга рабочих процессов (workflow). Основная сила — организация сложных ETL-процессов в виде управляемых графов задач (DAG — Directed Acyclic Graph).

## Основные компоненты Airflow

### DAG (Directed Acyclic Graph)

Структурированный набор задач с чётко определёнными зависимостями:

- задачи выполняются в строгом порядке, без циклических зависимостей;
- каждый DAG описывается кодом на Python;
- DAG позволяет визуализировать и контролировать последовательность задач.

### Task

Основная рабочая единица внутри DAG:

- может выполнять любой код на Python, SQL-запросы или системные команды;
- использует операторы Airflow (PythonOperator, BashOperator, PostgresOperator);
- позволяет конфигурировать время запуска, поведение при ошибках, условия выполнения.

### Scheduler

Планировщик, запускает DAG по расписанию:

- регулярно проверяет статус задач и запускает новые по графу;
- управляет состояниями (запуск, повтор, пропуск, завершение);
- обрабатывает расписания и зависимости.

### Executor

Управляет выполнением задач и масштабированием:

- **SequentialExecutor** — последовательно (для разработки);
- **LocalExecutor** — параллельно на одном узле;
- **CeleryExecutor** — распределённое выполнение через Celery;
- **KubernetesExecutor** — каждая задача отдельным подом в Kubernetes.

### Webserver

Веб-интерфейс для управления и мониторинга: визуальное отслеживание графов, ручной запуск и перезапуск задач, просмотр логов.

### Metadata Database

База метаданных (обычно PostgreSQL или MySQL): хранит информацию о DAG, задачах и их состояниях, историю выполнения.

## Развёртывание через Docker Compose (кратко)

1. Linux-сервер с Docker и Docker Compose.
2. `docker-compose.yaml` с сервисами: postgres (метаданные), redis (брокер Celery), webserver, scheduler, worker — образ apache/airflow:2.9.1, CeleryExecutor.
3. Инициализация: `docker-compose up airflow-init`.
4. Запуск: `docker-compose up -d`.
5. Web UI: `http://localhost:8080`, логин/пароль по умолчанию airflow/airflow.

## Создание первого DAG

```python
from airflow import DAG
from airflow.operators.python_operator import PythonOperator
from datetime import datetime, timedelta

def extract():
    print("Извлечение данных из источника...")

def transform():
    print("Преобразование и очистка данных...")

def load():
    print("Загрузка данных в хранилище...")

default_args = {
    'owner': 'airflow',
    'depends_on_past': False,
    'start_date': datetime(2023, 1, 1),
    'retries': 1,
    'retry_delay': timedelta(minutes=5),
}

with DAG(
    'etl_pipeline',
    default_args=default_args,
    description='Простой ETL-пайплайн',
    schedule_interval='@daily',
    catchup=False
) as dag:
    extract_task = PythonOperator(task_id='extract', python_callable=extract)
    transform_task = PythonOperator(task_id='transform', python_callable=transform)
    load_task = PythonOperator(task_id='load', python_callable=load)

    extract_task >> transform_task >> load_task
```

Порядок задаётся оператором `>>`: extract → transform → load.

## Советы по организации проектов

- Используйте шаблоны и переменные для переиспользования DAG-ов (переменные Airflow, Jinja-шаблоны в SQL).
- Настройте мониторинг, логирование и алерты (Slack, email).
- Оптимизируйте DAG-и для параллельного выполнения: избегайте длинных последовательных цепочек.

## Типичные ошибки

- Большие монолитные задачи: при падении придётся запускать весь процесс заново. Разбивайте на мелкие независимые компоненты.
- Отсутствие уведомлений: при ошибках нужно реагировать немедленно.
- Хранение секретов в коде: используйте переменные Airflow, секретные менеджеры (AWS, HashiCorp Vault).

## Масштабирование

- CeleryExecutor для распределённого выполнения на нескольких узлах.
- KubernetesExecutor для динамического масштабирования: каждая задача — под в кластере.

## Заключение

Airflow — мощный инструмент оркестрации ETL. Правильная настройка позволяет построить надёжные и прозрачные процессы, обеспечивающие качественную аналитику.
