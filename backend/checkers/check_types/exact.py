import re
import unicodedata
from checkers.matrix import check_matrix
from checkers.scoring import round_points


def normalize_text(value, check_config):
    text = str(value)
    # Remove invisible formatting controls such as U+202C copied from RTL/LTR text.
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Cf')
    if check_config.get('trim', True):
        text = text.strip()
    if check_config.get('normalize_whitespace', False):
        text = re.sub(r'\s+', ' ', text)
    if not check_config.get('case_sensitive', False):
        text = text.casefold()
    return text


class ExactChecker:
    def check(self, answer_value, check_config, max_points, *, show_expected=True):
        """
        Handles text_input (check_config.answer) and true_false_table (check_config.correct).
        Returns (points, comment).
        """
        if answer_value is None:
            return 0, 'Ответ не предоставлен'

        if 'matrix' in check_config:
            return check_matrix(answer_value, check_config, max_points, normalize_text)

        # multi_input: answers is a dict
        if 'answers' in check_config and isinstance(check_config['answers'], dict):
            correct = check_config['answers']
            given = answer_value if isinstance(answer_value, dict) else {}
            right = 0
            for key, expected in correct.items():
                got = normalize_text(given.get(key, ''), check_config)
                exp = normalize_text(expected, check_config)
                if got == exp:
                    right += 1
            if check_config.get('partial_scoring', True):
                return round_points(max_points * right / len(correct), check_config), f'{right} из {len(correct)} верно'
            return (max_points if right == len(correct) else 0), f'{right} из {len(correct)} верно'

        # true_false_table
        if 'correct' in check_config:
            correct = check_config['correct']
            given = answer_value.get('answers', [])
            if len(given) != len(correct):
                return 0, 'Неверное количество ответов'
            right = sum(1 for a, b in zip(given, correct) if a == b)
            if check_config.get('partial_scoring', True):
                points = round_points(max_points * right / len(correct), check_config)
                return points, f'{right} из {len(correct)} верно'
            else:
                return (max_points if right == len(correct) else 0), f'{right} из {len(correct)} верно'

        # text_input
        expected = normalize_text(check_config.get('answer', ''), check_config)
        given = normalize_text(answer_value.get('text', ''), check_config)

        if given == expected:
            return max_points, 'Верно'
        if not show_expected:
            return 0, 'Неверно'
        return 0, f'Неверно. Ожидалось: {check_config.get("answer", "")}'
