"""Admission rules shared by teacher configuration and execution snapshots."""
import math
import re

MODES = {'text', 'code', 'files', 'project', 'repository'}

def default_language(check_type, cfg, ui=None):
    return cfg.get('lang', (ui or {}).get('lang', 'python' if check_type in ('docker', 'tests_then_ai') else 'text'))


def validate_executor_config(question):
    if question['check_type'] not in ('docker', 'ai', 'tests_then_ai'): return
    cfg = question.get('check_config') or {}
    for key, minimum, maximum in (('max_files', 1, 100), ('max_file_bytes', 1, 52428800), ('max_total_bytes', 1, 52428800)):
        if key in cfg and (type(cfg[key]) is not int or not minimum <= cfg[key] <= maximum):
            raise ValueError(f'{key}: недопустимое ограничение')
    if 'submission_modes' in cfg and (not isinstance(cfg['submission_modes'], list) or not cfg['submission_modes']
        or any(not isinstance(mode, str) or mode not in MODES for mode in cfg['submission_modes'])):
        raise ValueError('Недопустимые способы сдачи')
    if 'allowed_extensions' in cfg and (not isinstance(cfg['allowed_extensions'], list) or len(cfg['allowed_extensions']) > 50
        or any(not isinstance(ext, str) or not re.fullmatch('[a-z0-9]{1,12}', ext) for ext in cfg['allowed_extensions'])):
        raise ValueError('Недопустимые расширения файлов')
    language = default_language(question['check_type'], cfg, question.get('ui_config'))
    if not isinstance(language, str) or not 1 <= len(language) <= 20: raise ValueError('Недопустимый язык')
    languages = cfg.get('allowed_languages', [language])
    if not isinstance(languages, list) or not languages or len(languages) > 20 or language not in languages:
        raise ValueError('Недопустимый список языков')
    if any(not isinstance(lang, str) or not 1 <= len(lang) <= 20 for lang in languages): raise ValueError('Недопустимый язык')
    if question['check_type'] in ('docker', 'tests_then_ai') and any(lang not in ('python', 'cpp', 'brainfuck') for lang in languages):
        raise ValueError('Тесты поддерживают Python, C++ и Brainfuck')
    if cfg.get('entrypoint'):
        from executor_service import safe_path
        safe_path(cfg['entrypoint'])
    for key in ('prompt', 'private_instructions', 'reference_answer'):
        if key in cfg and (not isinstance(cfg[key], str) or len(cfg[key]) > 200000): raise ValueError('Слишком большой текст проверки')
    if question['check_type'] not in ('docker', 'tests_then_ai'): return
    if question['check_type'] == 'tests_then_ai':
        validate_combined_config(cfg, question.get('max_points'))
    tests = cfg.get('tests')
    if not isinstance(tests, list) or not 1 <= len(tests) <= 200: raise ValueError('Требуется от 1 до 200 тестов')
    total = 0
    for test in tests:
        if not isinstance(test, dict): raise ValueError('Неверный тест')
        if 'hidden' in test and type(test['hidden']) is not bool: raise ValueError('hidden должен быть логическим значением')
        for key in ('input', 'expected'):
            value = test.get(key, '')
            if not isinstance(value, (str, int, float)) or isinstance(value, bool): raise ValueError('Недопустимое содержимое теста')
            size = len(str(value).encode())
            if size > 33554432: raise ValueError('Поле теста превышает 32 МиБ')
            total += size
        for settings in (cfg, test):
            for key, factor in (('time_limit', 1), ('time_limit_ms', .001)):
                if key in settings and (type(settings[key]) not in (int, float) or not math.isfinite(settings[key])
                        or not 0 < settings[key] * factor <= 30): raise ValueError('Лимит времени должен быть от 0 до 30 секунд')
    if total > 268435456: raise ValueError('Тесты превышают 256 МиБ')


def validate_combined_config(cfg, maximum):
    from checkers.scoring import valid_points
    for key, low, high in (('memory_limit', 128, 2048), ('output_limit', 1024, 8388608), ('process_limit', 16, 256)):
        if key in cfg and (type(cfg[key]) is not int or not low <= cfg[key] <= high):
            raise ValueError(f'{key}: недопустимое ограничение')
    if 'disable_swap' in cfg and type(cfg['disable_swap']) is not bool:
        raise ValueError('disable_swap должен быть логическим значением')
    groups = cfg.get('groups')
    if not isinstance(groups, list) or not 1 <= len(groups) <= 200:
        raise ValueError('Укажите группы диагностических тестов')
    ids = set()
    for group in groups:
        if (not isinstance(group, dict) or not isinstance(group.get('id'), str)
                or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', group['id']) or group['id'] in ids
                or not isinstance(group.get('name'), str) or not 1 <= len(group['name'].strip()) <= 100):
            raise ValueError('У группы нужны уникальный id и название')
        ids.add(group['id'])
    tests = cfg.get('tests')
    if (not isinstance(tests, list) or any(not isinstance(t, dict) or not isinstance(t.get('group'), str)
            or t['group'] not in ids for t in tests) or {t['group'] for t in tests} != ids):
        raise ValueError('Каждый тест должен принадлежать группе; пустые группы недопустимы')
    rows = cfg.get('rubric_criteria')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
        raise ValueError('Укажите от 1 до 20 критериев')
    titles = set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get('title'), str)
                or not 1 <= len(row['title'].strip()) <= 200 or row['title'].strip() in titles
                or not valid_points(row.get('maximum'), 1000000, cfg) or row['maximum'] <= 0
                or not isinstance(row.get('description', ''), str) or len(row.get('description', '')) > 4000):
            raise ValueError('У критерия нужны уникальное название, положительный вес и описание')
        titles.add(row['title'].strip())
    if maximum is not None and not math.isclose(sum(row['maximum'] for row in rows), maximum, abs_tol=1e-9):
        raise ValueError('Сумма весов критериев должна совпадать с максимальным баллом')
