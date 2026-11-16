import threading
import time


class Bakery:
    def __init__(self):
        self.capacity = 2  # 货架最多放 2 个面包
        self.shelf = []
        self.cond = threading.Condition()  # 创建条件变量（内部自带一把锁）

    def buy_bread(self, customer_name):
        # 1. 拿钥匙进店
        with self.cond:
            print(f"[{customer_name}] 进店，查看货架...")

            # 2. 牢记：必须用 while！货架是空的就必须去休息区等待
            while len(self.shelf) == 0:
                print(f"[{customer_name}] 发现货架空了！调用 wait() 释放锁并沉睡...")
                # 这一步：释放锁 -> 进休眠队列 -> 等唤醒 -> 重新抢到锁
                self.cond.wait()
                print(f"[{customer_name}] 被唤醒且重新抢到了锁！再次检查货架...")

            # 3. 此时已经重新持有锁，且货架一定有货，安全买走
            bread = self.shelf.pop(0)
            print(f"===> [{customer_name}] 成功买走 {bread}！当前剩余: {len(self.shelf)}")

            # 通知可能在等货架腾出空位的面包师
            self.cond.notify()

    def bake_bread(self, baker_name):
        with self.cond:
            while len(self.shelf) >= self.capacity:
                print(f"[师傅-{baker_name}] 货架满了，等别人买走...")
                self.cond.wait()

            # 烤出一个面包
            new_bread = f"法棍-{int(time.time() * 1000) % 1000}"
            self.shelf.append(new_bread)
            print(f"[师傅-{baker_name}] 烤出并上架了 {new_bread}！当前库存: {len(self.shelf)}")

            # 核心：唤醒在沙发上沉睡的顾客（但注意：师傅还没出门还钥匙呢！）
            print(f"[师傅-{baker_name}] 按响唤醒喇叭 notify()！")
            self.cond.notify()
            time.sleep(1)  # 模拟师傅还在店里打扫了 1 秒钟
            print(f"[师傅-{baker_name}] 打扫完毕，退出临界区，真正交出锁！")


# ================= 测试运行 =================
bakery = Bakery()

# 先让两个顾客去买面包（此时肯定没货，都会进入 wait 状态）
c1 = threading.Thread(target=bakery.buy_bread, args=("顾客小张",))
c2 = threading.Thread(target=bakery.buy_bread, args=("顾客小李",))

c1.start()
c2.start()

time.sleep(1)  # 确保两个顾客都已经进入等待区

# 启动面包师做面包
b = threading.Thread(target=bakery.bake_bread, args=("王师傅",))
b.start()