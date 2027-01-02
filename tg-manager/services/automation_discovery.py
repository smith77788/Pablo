import logging
from typing import Dict, Any, List

logger = logging.getLogger(__name__)

class AutomationDiscoveryService:
    """Сервис обнаружения рутинного труда продавца и формирования сценариев автоматизации."""
    
    @staticmethod
    def analyze_routines(actions_history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Анализирует историю действий и возвращает предложения по автоматизации."""
        counts: Dict[str, int] = {}
        for act in actions_history:
            action_type = act.get("type", "unknown")
            counts[action_type] = counts.get(action_type, 0) + 1

        suggestions = []
        for action_type, count in counts.items():
            if count >= 3:
                suggestions.append({
                    "scenario_type": action_type,
                    "count": count,
                    "title": f"Автоматизация рутины: {action_type}",
                    "description": f"Обнаружено {count} повторяющихся действий '{action_type}'. Рекомендуется создать автоматический сценарий."
                })
        return suggestions
