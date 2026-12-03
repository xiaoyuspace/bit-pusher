"""平台注册表：统一分发不同平台的校验与发布逻辑。"""
from platforms.base import PlatformAdapter
from platforms.weibo import WeiboAdapter


class XAdapter(PlatformAdapter):
    platform_id = 'x'
    display_name = 'X / Twitter'
    enabled = True
    url_pattern = r'https://(?:x\.com|twitter\.com)/[A-Za-z0-9_]+/status/[0-9]+'
    url_error = '请提供核实后的完整帖子链接。'

    def publish(self, publisher, task, prepare_only: bool = False):
        return publisher.execute_x(task, prepare_only=prepare_only)


class BilibiliAdapter(PlatformAdapter):
    platform_id = 'bilibili'
    display_name = '哔哩哔哩'
    enabled = True
    url_pattern = r'https://www\.bilibili\.com/video/(?:BV[A-Za-z0-9]{10}|av[0-9]+)/?'
    url_error = '请提供 B 站视频详情链接。'

    def publish(self, publisher, task, prepare_only: bool = False):
        import bilibili
        return bilibili.publish(publisher, task)


ADAPTERS: dict[str, PlatformAdapter] = {
    'x': XAdapter(),
    'bilibili': BilibiliAdapter(),
    'weibo': WeiboAdapter(),
}


def get_adapter(platform_id: str) -> PlatformAdapter:
    adapter = ADAPTERS.get(platform_id or 'x')
    if not adapter:
        raise ValueError(f'不支持的发布平台：{platform_id}')
    return adapter


def list_platforms() -> list[dict]:
    return [
        {
            'id': adapter.platform_id,
            'name': adapter.display_name,
            'enabled': adapter.enabled,
        }
        for adapter in ADAPTERS.values()
    ]
