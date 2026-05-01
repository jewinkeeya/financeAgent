"""任务 store 拆分后的内部实现包。"""

# 子模块只被 facade 或同包模块导入，避免反向依赖原 store facade 形成循环导入。
