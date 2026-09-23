"""共享原语：repository（async DB）+ exceptions + geo。

所有子代理 service 层都从这里 import，不直接 import 各 @tool 包装函数。
@tool 装饰会做参数序列化 + 异常转字符串，子代理 service 层不需要这层开销，
直接 await 裸 async 函数即可。
"""
