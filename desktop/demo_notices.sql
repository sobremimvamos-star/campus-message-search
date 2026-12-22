WITH demo(key, title, category, summary, days_until_due, importance) AS (
    VALUES
        ('lab', '【示例】实验室开放日预约', '活动', '任选一个开放时段，和组员一起参观演示实验室。', 2, 4),
        ('project', '【示例】课程项目选题登记', '教务', '小组讨论后提交选题名称和分工。', 4, 3),
        ('lecture', '【示例】数据可视化分享会', '讲座', '带一张想改进的图表参加课堂练习。', 6, 2),
        ('contest', '【示例】创新竞赛组队报名', '竞赛', '确定队伍成员，准备一份一页项目构想。', 10, 3)
)
INSERT OR IGNORE INTO notices (
    source_id, fingerprint, title, site_category, department, publish_date,
    content_html, content_text, content_fetched, ai_category, ai_summary,
    ai_deadline, ai_importance, ai_status, ai_model
)
SELECT 1, 'fictional-demo:' || key, title, category, '虚构示例', DATE('now', 'localtime'),
       '<p>' || summary || '</p><p>这是一条供试用的虚构通知。</p>',
       summary || '这是一条供试用的虚构通知。', 1, category, summary,
       DATE('now', 'localtime', '+' || days_until_due || ' days'), importance, 'done', 'demo-sample'
FROM demo
