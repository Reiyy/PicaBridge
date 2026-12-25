-- 为高频查询与排序补充二级索引
CREATE INDEX idx_users_exp ON users (exp);
CREATE INDEX idx_comic_info_views ON comic_info (viewsCount);
CREATE INDEX idx_comments_comic_parent_created ON comments (comic_id, parent_id, created_at);
CREATE INDEX idx_comments_parent_created ON comments (parent_id, created_at);

-- 修复旧版默认管理员未哈希的明文密保答案（仅当仍为初始明文时更新）
UPDATE users
SET answer1 = '$2b$12$JwEBucoXaLMW2N5Apd/jre8TOLmcxMs9EY5aYKl.pRPQTQsORBfL6',
    answer2 = '$2b$12$BELB9K8gMN30aS1dV18duOu0d7qweSwgMedM3u3PsE7mwb8Wlt9PO',
    answer3 = '$2b$12$q67xnBN1EUTJbsaNs7e.ZOmIJTL4GaNJpwkuukI4PTdPeDq62khPy'
WHERE id = '7v5za3f62102s6t81wue5uyo'
  AND answer1 = '1' AND answer2 = '2' AND answer3 = '3';
