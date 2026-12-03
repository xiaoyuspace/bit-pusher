"""平台发布适配器基类与接口契约。"""
import re


class PlatformAdapter:
    platform_id = ''
    display_name = ''
    enabled = False
    url_pattern = ''
    url_error = '请提供有效的作品链接。'

    def validate_url(self, url: str) -> None:
        if not self.url_pattern or not re.fullmatch(self.url_pattern, url):
            raise ValueError(self.url_error)

    def publish(self, publisher, task, prepare_only: bool = False):
        raise NotImplementedError(f'平台 {self.display_name or self.platform_id} 尚未启用发布功能。')
