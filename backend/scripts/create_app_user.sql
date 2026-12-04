\set ON_ERROR_STOP on

BEGIN;

-- 创建 API 专用账号，密码稍后单独设置
CREATE ROLE agent_app
    LOGIN
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOREPLICATION
    NOBYPASSRLS;

-- 收回所有用户默认拥有的数据库权限
REVOKE ALL ON DATABASE agent_learning FROM PUBLIC;

-- 允许 API 账号连接这个数据库
GRANT CONNECT ON DATABASE agent_learning TO agent_app;

-- 创建专门存放业务表的空间
CREATE SCHEMA app AUTHORIZATION agent_owner;

-- 收回默认 public 空间的公共权限
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- 允许 API 账号访问 app 空间，但不允许建表
GRANT USAGE ON SCHEMA app TO agent_app;

-- 管理账号将来创建的业务表，自动授予 API 增删改查权限
ALTER DEFAULT PRIVILEGES
    FOR ROLE agent_owner
    IN SCHEMA app
    GRANT SELECT, INSERT, UPDATE, DELETE
    ON TABLES TO agent_app;

-- 允许使用将来创建的序列，例如生成自增编号
ALTER DEFAULT PRIVILEGES
    FOR ROLE agent_owner
    IN SCHEMA app
    GRANT USAGE, SELECT
    ON SEQUENCES TO agent_app;

-- API 查询表时，默认在 app 空间查找
ALTER ROLE agent_app
    IN DATABASE agent_learning
    SET search_path = app;

COMMIT;