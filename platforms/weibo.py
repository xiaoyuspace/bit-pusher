"""微博发布适配器骨架（预留扩展接口，暂未开放发布）。"""
from platforms.base import PlatformAdapter


class WeiboAdapter(PlatformAdapter):
    platform_id = 'weibo'
    display_name = '微博'
    enabled = False
    url_pattern = r'https://(?:weibo\.com|m\.weibo\.cn)/[A-Za-z0-9_]+/[A-Za-z0-9]+/?'
    url_error = '请提供微博正文详情链接。'

    def publish(self, publisher, task, prepare_only: bool = False):
        raise ValueError('微博发布模块正在规划中，暂未启用。')
