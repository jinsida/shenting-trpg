"""状态唯一写入口：类型化写、快照/恢复、拒绝直接赋值。"""
class StateStoreError(Exception):
    pass

class StateStore:
    def __init__(self):
        self._types = {}
        self._entities = {}
        self.register_type("pc", {"name": str, "hp": int, "san": int})
    def register_type(self, name, fields):
        if name in self._types:
            raise StateStoreError(f"类型已存在: {name}")
        self._types[name] = dict(fields)
    def _typed(self, type_name, key, value):
        spec = self._types.get(type_name)
        if spec is None:
            raise StateStoreError(f"未知类型: {type_name}")
        if key not in spec:
            raise StateStoreError(f"{type_name} 无字段: {key}")
        expected = spec[key]
        if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            raise StateStoreError(f"{type_name}.{key} 需要 {expected.__name__}，收到 {type(value).__name__}")
        return value
    def check_field(self, entity_id, key, value):
        entity = self._entities.get(entity_id)
        if entity is None:
            raise StateStoreError(f"无此实体: {entity_id}")
        return self._typed(entity["type"], key, value)
    def create_entity(self, entity_id, type_name, fields):
        if entity_id in self._entities:
            raise StateStoreError(f"实体已存在: {entity_id}")
        if type_name not in self._types:
            raise StateStoreError(f"未知类型: {type_name}")
        clean = {k: self._typed(type_name, k, v) for k, v in fields.items()}
        self._entities[entity_id] = {"type": type_name, "fields": clean}
    def set_field(self, entity_id, key, value):
        entity = self._entities.get(entity_id)
        if entity is None:
            raise StateStoreError(f"无此实体: {entity_id}")
        entity["fields"][key] = self._typed(entity["type"], key, value)
    def get_field(self, entity_id, key):
        entity = self._entities.get(entity_id)
        if entity is None:
            raise StateStoreError(f"无此实体: {entity_id}")
        return entity["fields"].get(key)
    def __setitem__(self, key, value):
        raise TypeError("禁止直接写状态：请经 set_field/create_entity")
