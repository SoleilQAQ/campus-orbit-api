from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.grade_aggregation import aggregate_grades, classify_row

from .models import PlatformUser, WeatherSwitch, AiPromptTemplate, AiAnalysisHistory, AiConfig, WeatherConfig


_LEGACY_COLUMNS = (
    "序号",
    "开课学期",
    "课程编号",
    "课程名称",
    "成绩",
    "成绩标识",
    "学分",
    "总学时",
    "绩点",
    "补重学期",
    "考核方式",
    "考试性质",
    "课程属性",
    "课程性质",
    "通选课类别",
)

_KNOWN_HEADERS = ("课程编号", "课程号", "课程名称", "课程名", "成绩", "绩点", "学分")


def _grade_raw_row(g) -> dict:
    """把库行还原成上游中文表头行，供聚合与及格判定使用。"""
    raw = dict(g.raw_json) if isinstance(g.raw_json, dict) else {}

    # 旧解析器在缺列时按列序号存成 {"0": ..., "1": ...}；按上游表头顺序还原。
    if raw and not any(key in raw for key in _KNOWN_HEADERS):
        legacy = {}
        for key, value in raw.items():
            if isinstance(key, str) and key.isdigit():
                index = int(key)
                if 0 <= index < len(_LEGACY_COLUMNS):
                    legacy[_LEGACY_COLUMNS[index]] = value
        if legacy:
            raw = legacy

    fallbacks = (
        ("课程编号", getattr(g, "course_code", None)),
        ("课程名称", getattr(g, "course_name", None)),
        ("学分", getattr(g, "credit", None)),
        ("成绩", getattr(g, "score", None)),
        ("绩点", getattr(g, "gpa", None)),
        ("开课学期", getattr(g, "row_semester", None)),
        ("补重学期", getattr(g, "makeup_semester", None)),
        ("考试性质", getattr(g, "attempt_type", None)),
        ("成绩标识", getattr(g, "grade_flag", None)),
    )
    for key, value in fallbacks:
        if value is not None and not raw.get(key):
            raw[key] = value
    return raw


class PlatformRepo:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_user_by_username(self, username: str) -> PlatformUser | None:
        q = await self.db.execute(select(PlatformUser).where(PlatformUser.username == username))
        return q.scalar_one_or_none()

    async def create_user(self, *, username: str, role: str, student_id: str | None, password_hash: str | None) -> PlatformUser:
        u = PlatformUser(username=username, role=role, student_id=student_id, password_hash=password_hash, is_enabled=True)
        self.db.add(u)
        await self.db.flush()
        return u

    async def list_users(self, role: str | None = None) -> list[PlatformUser]:
        stmt = select(PlatformUser).order_by(PlatformUser.created_at.desc())
        if role:
            stmt = stmt.where(PlatformUser.role == role)
        q = await self.db.execute(stmt)
        return list(q.scalars().all())

    async def set_user_enabled(self, user_id, enabled: bool) -> None:
        u = await self.db.get(PlatformUser, user_id)
        if not u:
            return
        u.is_enabled = enabled
        await self.db.flush()

    async def get_or_create_weather_switch(self, enabled_default: bool) -> WeatherSwitch:
        q = await self.db.execute(select(WeatherSwitch).limit(1))
        ws = q.scalar_one_or_none()
        if ws:
            return ws
        ws = WeatherSwitch(enabled=enabled_default)
        self.db.add(ws)
        await self.db.flush()
        return ws

    async def get_prompts(self, role: str = "student") -> list[AiPromptTemplate]:
        q = await self.db.execute(
            select(AiPromptTemplate).where(AiPromptTemplate.role == role, AiPromptTemplate.is_enabled == True)  # noqa
        )
        return list(q.scalars().all())

    async def get_prompt_by_id(self, pid) -> AiPromptTemplate | None:
        return await self.db.get(AiPromptTemplate, pid)

    async def add_analysis(self, hist: AiAnalysisHistory) -> None:
        self.db.add(hist)
        await self.db.flush()

    async def get_analysis_history(self, user_id, page: int = 1, page_size: int = 10) -> tuple[list[AiAnalysisHistory], int]:
        """获取用户的 AI 分析历史（分页）"""
        from sqlalchemy import func
        
        # 获取总数
        count_q = await self.db.execute(
            select(func.count()).select_from(AiAnalysisHistory).where(AiAnalysisHistory.user_id == user_id)
        )
        total = count_q.scalar() or 0
        
        # 获取分页数据
        offset = (page - 1) * page_size
        q = await self.db.execute(
            select(AiAnalysisHistory)
            .where(AiAnalysisHistory.user_id == user_id)
            .order_by(AiAnalysisHistory.created_at.desc())
            .offset(offset)
            .limit(page_size)
        )
        items = list(q.scalars().all())
        return items, total

    async def delete_analysis_history(self, user_id, history_id) -> bool:
        """删除用户的 AI 分析历史记录（只能删除自己的）"""
        hist = await self.db.get(AiAnalysisHistory, history_id)
        if not hist or hist.user_id != user_id:
            return False
        await self.db.delete(hist)
        await self.db.flush()
        return True

    async def get_or_create_ai_config(self) -> AiConfig:
        """获取或创建 AI 配置（全局单例）"""
        q = await self.db.execute(select(AiConfig).limit(1))
        cfg = q.scalar_one_or_none()
        if cfg:
            return cfg
        # 创建默认配置
        cfg = AiConfig(
            enabled=False,
            api_url="",
            api_token="",
            model="",
            temperature=0.7,
            max_tokens=2000,
            prompt_template="",
        )
        self.db.add(cfg)
        await self.db.flush()
        return cfg

    async def update_ai_config(
        self,
        *,
        enabled: bool,
        api_url: str,
        api_token: str,
        model: str,
        temperature: float,
        max_tokens: int,
        prompt_template: str,
    ) -> AiConfig:
        """更新 AI 配置"""
        cfg = await self.get_or_create_ai_config()
        cfg.enabled = enabled
        cfg.api_url = api_url
        cfg.api_token = api_token
        cfg.model = model
        cfg.temperature = temperature
        cfg.max_tokens = max_tokens
        cfg.prompt_template = prompt_template
        await self.db.flush()
        return cfg

    async def search_students(self, keyword: str) -> dict:
        """
        根据关键字精确查找学生信息（从 academic_user 表）
        优先按学号精确匹配，其次按姓名精确匹配
        
        Args:
            keyword: 搜索关键字（学号或姓名）
            
        Returns:
            包含匹配结果的字典：
            - 如果只有一个匹配：返回完整的 StudentDetailInfo
            - 如果有多个同名：返回候选列表供用户选择
            - 如果没有匹配：返回空结果
        """
        from app.models.academic_models import AcademicUser, AcademicGrade
        from sqlalchemy import or_
        
        # 1. 首先尝试按学号精确匹配
        stmt = select(AcademicUser).where(AcademicUser.student_id == keyword)
        q = await self.db.execute(stmt)
        user = q.scalar_one_or_none()
        
        if user:
            # 学号精确匹配，返回单个学生的详细信息
            detail = await self._build_student_detail(user)
            return {
                "matchType": "exact",  # 精确匹配
                "count": 1,
                "data": detail,
                "candidates": None,
            }
        
        # 2. 按姓名精确匹配
        stmt = select(AcademicUser).where(AcademicUser.name == keyword).order_by(AcademicUser.student_id)
        q = await self.db.execute(stmt)
        users = list(q.scalars().all())
        
        if len(users) == 1:
            # 只有一个同名学生，返回详细信息
            detail = await self._build_student_detail(users[0])
            return {
                "matchType": "exact",
                "count": 1,
                "data": detail,
                "candidates": None,
            }
        elif len(users) > 1:
            # 存在同名学生，返回候选列表供用户选择
            candidates = []
            for u in users:
                platform_user = await self.get_user_by_username(u.student_id)
                candidates.append({
                    "studentId": u.student_id,
                    "name": u.name,
                    "className": u.class_name,
                    "major": u.major,
                    "grade": u.enrollment_year,
                    "college": u.college,
                    "isRegistered": platform_user is not None,
                })
            return {
                "matchType": "multiple",  # 多个匹配（同名）
                "count": len(users),
                "data": None,
                "candidates": candidates,
            }
        
        # 3. 没有精确匹配，返回空结果
        return {
            "matchType": "none",  # 无匹配
            "count": 0,
            "data": None,
            "candidates": None,
        }

    def _parse_credit(self, credit_value) -> float:
        """
        解析学分值，支持多种格式
        
        Args:
            credit_value: 学分值（可能是字符串、数字或None）
            
        Returns:
            学分浮点数
        """
        if credit_value is None:
            return 0.0
        
        # 如果已经是数字
        if isinstance(credit_value, (int, float)):
            return float(credit_value)
        
        # 字符串处理
        credit_str = str(credit_value).strip()
        if not credit_str:
            return 0.0
        
        try:
            return float(credit_str)
        except (ValueError, TypeError):
            return 0.0

    def _parse_gpa(self, gpa_value) -> float | None:
        """
        解析绩点值
        
        Args:
            gpa_value: 绩点值
            
        Returns:
            绩点浮点数或None
        """
        if gpa_value is None:
            return None
        
        if isinstance(gpa_value, (int, float)):
            return float(gpa_value)
        
        gpa_str = str(gpa_value).strip()
        if not gpa_str:
            return None
        
        try:
            return float(gpa_str)
        except (ValueError, TypeError):
            return None

    async def _build_student_detail(self, user) -> dict:
        """
        构建单个学生的详细信息（StudentDetailInfo 格式）
        
        统计逻辑：直接使用 aggregate_grades(caliber="max") 的 stats，无数据时为 None。

        Args:
            user: AcademicUser 对象
            
        Returns:
            StudentDetailInfo 格式的字典
        """
        from app.models.academic_models import AcademicGrade
        
        # 查询该学生在平台的登录状态
        platform_user = await self.get_user_by_username(user.student_id)
        
        # 查询该学生的成绩（按学期降序、课程名排序）
        grades_stmt = select(AcademicGrade).where(
            AcademicGrade.student_id == user.student_id
        ).order_by(AcademicGrade.semester.desc(), AcademicGrade.course_name)
        grades_q = await self.db.execute(grades_stmt)
        grades = list(grades_q.scalars().all())
        
        # 构建成绩列表
        grades_list = []
        raw_rows = []

        for g in grades:
            raw_row = _grade_raw_row(g)
            raw_rows.append(raw_row)

            # 解析学分
            credit = self._parse_credit(raw_row.get("学分") or g.credit)

            # 解析绩点
            gpa = self._parse_gpa(raw_row.get("绩点") or g.gpa)

            # 成绩字符串
            score_str = raw_row.get("成绩") or g.score or ""

            # 及格态保持三态：无法判断时为 None，不默认及格/不及格；
            # passReason 让前端区分缓考与未知。
            is_passed, pass_reason = classify_row(raw_row)

            # 添加到成绩列表（所有记录都返回）
            grades_list.append({
                "courseCode": raw_row.get("课程编号") or g.course_code,
                "courseName": raw_row.get("课程名称") or g.course_name,
                "credit": credit,
                "score": score_str,
                "gpa": gpa,
                "semester": g.semester,
                "isPassed": is_passed,
                "passReason": pass_reason,
            })

        stats = aggregate_grades(raw_rows, caliber="max")["stats"]
        # 平台旧字段 totalCredits 一直表示“已获学分”；新模块的所修总学分是
        # stats.totalCredits，直接复用会让管理端数字悄悄变大。
        statistics = {
            **stats,
            "totalCredits": stats["earnedCredits"] if raw_rows else None,
        }

        return {
            "student": {
                "studentId": user.student_id,
                "name": user.name,
                "className": user.class_name,
                "major": user.major,
                "grade": user.enrollment_year,
                "college": user.college,
                "isEnabled": platform_user.is_enabled if platform_user else None,
                "isRegistered": platform_user is not None,
            },
            "grades": grades_list,
            "statistics": statistics,
        }

    # -------- 天气配置相关方法 --------
    async def get_or_create_weather_config(self) -> WeatherConfig:
        """获取或创建天气配置（全局单例）"""
        q = await self.db.execute(select(WeatherConfig).limit(1))
        cfg = q.scalar_one_or_none()
        if cfg:
            return cfg
        
        # 创建默认配置
        default_providers = [
            {
                "id": "openweathermap",
                "name": "OpenWeatherMap",
                "enabled": True,
                "priority": 1,
                "api_url": "https://api.openweathermap.org/data/2.5/weather",
                "api_key": "",
                "field_mapping": {
                    "temperature": "main.temp",
                    "humidity": "main.humidity",
                    "description": "weather[0].description",
                    "icon": "weather[0].icon",
                    "wind_speed": "wind.speed",
                    "city": "name"
                },
                "request_params": {
                    "units": "metric",
                    "lang": "zh_cn"
                }
            }
        ]
        
        cfg = WeatherConfig(
            enabled=True,
            providers=default_providers,
            fallback_data={
                "city": "北京",
                "temperature": 20,
                "humidity": 50,
                "description": "晴"
            },
            cache_minutes=30,
            timeout_seconds=10,
        )
        self.db.add(cfg)
        await self.db.flush()
        return cfg

    async def update_weather_config(
        self,
        *,
        enabled: bool,
        providers: list,
        fallback_data: dict | None,
        cache_minutes: int,
        timeout_seconds: int,
    ) -> WeatherConfig:
        """更新天气配置"""
        cfg = await self.get_or_create_weather_config()
        cfg.enabled = enabled
        cfg.providers = providers
        cfg.fallback_data = fallback_data
        cfg.cache_minutes = cache_minutes
        cfg.timeout_seconds = timeout_seconds
        await self.db.flush()
        return cfg
