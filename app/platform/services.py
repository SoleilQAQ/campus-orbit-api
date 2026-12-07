from datetime import datetime, timedelta, timezone
import uuid
import math
import logging

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.grade_aggregation import aggregate_grades

from .repo import PlatformRepo
from .security import (
    hash_password,
    verify_password,
    verify_password_async,
    create_access_token,
    create_refresh_token,
)
from .redis_client import get_redis, redis_set_json, redis_get_json
from .settings import platform_settings
from .models import AiAnalysisHistory, PlatformUser

# 这里复用你已有的教务 service（你项目里已有 semesters/grades/me/schedule 接口就更好）
# 如果你的路径不叫 app.services.academic_service，改下面导入即可
try:
    from app.services.academic_service import AcademicService  # type: ignore
except Exception:  # pragma: no cover
    AcademicService = None  # type: ignore

logger = logging.getLogger(__name__)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = PlatformRepo(db)

    async def login_admin(self, username: str, password: str) -> dict:
        u = await self.repo.get_user_by_username(username)
        if not u or u.role != "admin":
            return {"ok": False, "msg": "管理员账号不存在"}
        if not u.is_enabled:
            return {"ok": False, "msg": "该管理员已被禁用"}
        if not u.password_hash or not await verify_password_async(password, u.password_hash):
            return {"ok": False, "msg": "密码错误"}

        access = create_access_token(subject=str(u.id), role="admin")
        refresh = create_refresh_token()

        r = await get_redis()
        await r.setex(f"auth:refresh:{refresh}", int(timedelta(days=platform_settings.refresh_token_days).total_seconds()), str(u.id))

        exp = datetime.now() + timedelta(minutes=platform_settings.access_token_minutes)
        # 返回毫秒时间戳，前端更容易处理
        expires_ms = int(exp.timestamp() * 1000)
        return {
            "ok": True,
            "data": {
                "username": u.username,
                "roles": ["admin"],
                "accessToken": access,
                "refreshToken": refresh,
                "expires": expires_ms,
            },
        }

    async def _issue_tokens(self, user: PlatformUser) -> dict:
        """为已存在且启用的平台用户签发 access/refresh token。"""
        access = create_access_token(subject=str(user.id), role=user.role)
        refresh = create_refresh_token()
        redis = await get_redis()
        await redis.set(
            f"auth:refresh:{refresh}",
            str(user.id),
            ex=int(timedelta(days=platform_settings.refresh_token_days).total_seconds()),
        )

        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=platform_settings.access_token_minutes
        )
        return {
            "username": user.username,
            "roles": [user.role],
            "accessToken": access,
            "refreshToken": refresh,
            "expires": int(expires_at.timestamp() * 1000),
        }

    async def refresh_access_token(self, refresh_token: str) -> dict | None:
        """消费旧 refresh token 并轮换出一组新 token。"""
        if not refresh_token:
            return None

        redis = await get_redis()
        user_id = await redis.getdel(f"auth:refresh:{refresh_token}")
        if not user_id:
            return None

        try:
            user = await self.db.get(PlatformUser, uuid.UUID(str(user_id)))
        except (ValueError, TypeError):
            return None
        if not user or not user.is_enabled:
            return None

        return await self._issue_tokens(user)

    async def login_student(self, username: str, password: str) -> dict:
        # username 推荐直接学号
        u = await self.repo.get_user_by_username(username)
        if u and u.role != "student":
            return {"ok": False, "msg": "该账号不是学生账号"}
        if u and not u.is_enabled:
            return {"ok": False, "msg": "该学生已被管理员禁止登录"}

        if AcademicService is None:
            return {"ok": False, "msg": "后端缺少 AcademicService（请检查导入路径）"}

        # 1) 先用教务系统校验账号密码 + 拿 session（你现有 AcademicService.login 已打通）
        acad = AcademicService(self.db)
        lr = await acad.login(username=username, password=password, request_id=None)
        if not lr.get("success"):
            return {"ok": False, "msg": "教务系统登录失败（账号或密码错误/验证码/站点异常）"}

        # AcademicService.login() 返回 {"success": True, "data": {"sessionId": ...}}
        lr_data = lr.get("data") or {}
        session_id = lr_data.get("sessionId") or lr_data.get("session_id") or lr.get("session_id") or lr.get("sessionId")
        if not session_id:
            # 兜底：如果你 AcademicService 的返回字段不同，改这里
            return {"ok": False, "msg": "教务登录成功但未返回 session_id（请对齐 AcademicService 返回值）"}

        # 2) 若平台用户不存在：按策略创建/拒绝
        if not u:
            if not platform_settings.student_auto_provision:
                return {"ok": False, "msg": "该学生未被管理员批准开通"}
            u = await self.repo.create_user(username=username, role="student", student_id=username, password_hash=None)
            await self.db.commit()  # 提交新用户到数据库

        # 3) 把教务 session 放 redis（不存密码）
        r = await get_redis()
        await r.setex(f"acad:sess:{u.id}", 8 * 3600, session_id)  # 8h

        # 4) 发 JWT
        access = create_access_token(subject=str(u.id), role="student")
        refresh = create_refresh_token()
        await r.setex(f"auth:refresh:{refresh}", int(timedelta(days=platform_settings.refresh_token_days).total_seconds()), str(u.id))

        exp = datetime.now() + timedelta(minutes=platform_settings.access_token_minutes)
        # 返回毫秒时间戳，前端更容易处理
        expires_ms = int(exp.timestamp() * 1000)
        return {
            "ok": True,
            "data": {
                "username": u.username,
                "roles": ["student"],
                "accessToken": access,
                "refreshToken": refresh,
                "expires": expires_ms,
            },
        }


class WeatherSwitchService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = PlatformRepo(db)

    async def get_switch(self) -> dict:
        ws = await self.repo.get_or_create_weather_switch(platform_settings.weather_enabled_default)
        await redis_set_json("weather:enabled", {"enabled": ws.enabled}, ttl_seconds=3600)
        return {"enabled": ws.enabled}

    async def set_switch(self, enabled: bool) -> dict:
        ws = await self.repo.get_or_create_weather_switch(platform_settings.weather_enabled_default)
        ws.enabled = enabled
        await self.db.flush()
        await redis_set_json("weather:enabled", {"enabled": ws.enabled}, ttl_seconds=3600)
        return {"enabled": ws.enabled}

    async def set_backup_payload(self, payload: dict) -> None:
        ws = await self.repo.get_or_create_weather_switch(platform_settings.weather_enabled_default)
        ws.last_backup_json = payload
        await self.db.flush()

    async def get_backup_payload(self) -> dict | None:
        ws = await self.repo.get_or_create_weather_switch(platform_settings.weather_enabled_default)
        return ws.last_backup_json


def _score_bucket(score: float) -> str:
    if score >= 90:
        return "90+"
    if score >= 80:
        return "80-89"
    if score >= 70:
        return "70-79"
    if score >= 60:
        return "60-69"
    return "<60"


def _analysis_stats(aggregated: dict) -> dict:
    """聚合 stats + AI/本地分析用的明细、Top/Bottom 与分布。"""
    items = []
    for entry in aggregated["courses"]:
        counted = entry["counted"]
        if counted is None:
            continue
        items.append({
            "course": entry["courseName"] or "未知课程",
            "score": counted["scoreValue"],
            "score_str": counted["score"],
            "credit": entry["credit"] or 0.0,
            "gpa": counted["gpaValue"],
            "isPassed": counted["passed"],
            "passReason": counted["passReason"],
        })

    scored = [item for item in items if item["score"] is not None]
    top = sorted(scored, key=lambda item: item["score"], reverse=True)[:5]
    bottom = sorted(scored, key=lambda item: item["score"])[:5]

    dist: dict[str, int] = {}
    for item in scored:
        bucket = _score_bucket(item["score"])
        dist[bucket] = dist.get(bucket, 0) + 1

    return {
        **aggregated["stats"],
        "items": items,
        "top": top,
        "bottom": bottom,
        "dist": dist,
    }


def _format_grades_for_prompt(items: list[dict]) -> str:
    """
    将成绩数据格式化为适合 prompt 的文本
    
    Args:
        items: 课程成绩列表
        
    Returns:
        格式化后的成绩文本
    """
    if not items:
        return "暂无成绩数据"
    
    lines = []
    for item in items:
        course = item.get("course", "未知课程")
        score = item.get("score_str") or item.get("score")
        credit = item.get("credit", 0)
        gpa = item.get("gpa")
        
        # 格式化输出
        if gpa is not None:
            lines.append(f"- {course}: {score}分, {credit}学分, 绩点{gpa}")
        else:
            lines.append(f"- {course}: {score}分, {credit}学分")
    return "\n".join(lines)


class StudentService:
    def __init__(self, db: AsyncSession, user_id: uuid.UUID):
        self.db = db
        self.user_id = user_id
        self.repo = PlatformRepo(db)

    async def _get_acad_session_id(self) -> str | None:
        r = await get_redis()
        return await r.get(f"acad:sess:{self.user_id}")

    async def get_profile(self) -> dict:
        sess = await self._get_acad_session_id()
        if not sess:
            return {"ok": False, "msg": "教务会话已过期，请重新登录"}

        acad = AcademicService(self.db)
        data = await acad.me(session_id=sess, request_id=None)
        return {"ok": bool(data.get("success")), "data": data}

    async def get_semesters(self) -> dict:
        sess = await self._get_acad_session_id()
        if not sess:
            return {"ok": False, "msg": "教务会话已过期，请重新登录"}
        acad = AcademicService(self.db)
        data = await acad.semesters(session_id=sess, request_id=None)
        return {"ok": bool(data.get("success")), "data": data}

    async def get_grades(
        self,
        semester: str = "",
        *,
        caliber: str = "max",
        refresh: bool = False,
    ) -> dict:
        sess = await self._get_acad_session_id()
        if not sess:
            return {"ok": False, "msg": "教务会话已过期，请重新登录"}
        acad = AcademicService(self.db)
        data = await acad.grades(
            session_id=sess,
            semester=semester,
            caliber=caliber,
            request_id=None,
            refresh=refresh,
        )
        return {"ok": bool(data.get("success")), "data": data}

    async def get_schedule(self, xnxq: str = "") -> dict:
        sess = await self._get_acad_session_id()
        if not sess:
            return {"ok": False, "msg": "教务会话已过期，请重新登录"}
        acad = AcademicService(self.db)
        data = await acad.schedule(session_id=sess, xnxq=xnxq, request_id=None)
        return {"ok": bool(data.get("success")), "data": data}

    async def _get_student_name(self) -> str:
        """获取学生姓名"""
        try:
            profile = await self.get_profile()
            if profile.get("ok") and profile.get("data"):
                data = profile["data"].get("data", {})
                return data.get("name", "") or data.get("姓名", "") or "同学"
        except Exception:
            pass
        return "同学"

    async def _call_ai_api(self, prompt: str) -> str | None:
        """
        调用 AI API 进行分析
        
        Args:
            prompt: 完整的提示词（已替换占位符）
            
        Returns:
            AI 返回的分析结果，失败返回 None
        """
        cfg = await self.repo.get_or_create_ai_config()
        
        # 检查 AI 是否启用
        if not cfg.enabled:
            logger.info("AI 功能未启用，跳过 AI 分析")
            return None
        
        if not cfg.api_url or not cfg.api_token:
            logger.warning("AI API URL 或 Token 未配置")
            return None
        
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    cfg.api_url,
                    headers={
                        "Authorization": f"Bearer {cfg.api_token}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": cfg.model or "gpt-3.5-turbo",
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": cfg.temperature,
                        "max_tokens": cfg.max_tokens,
                    },
                )
                
                if resp.status_code != 200:
                    logger.error(f"AI API 返回错误: {resp.status_code} - {resp.text[:500]}")
                    return None
                
                result = resp.json()
                content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
                return content if content else None
                
        except httpx.TimeoutException:
            logger.error("AI API 请求超时")
            return None
        except Exception as e:
            logger.error(f"AI API 请求失败: {str(e)}")
            return None

    async def _build_ai_prompt(self, *, prompt_template: str, stats: dict, student_name: str) -> str:
        """
        构建 AI 分析的完整 prompt
        
        Args:
            prompt_template: prompt 模板（包含占位符）
            stats: 成绩统计信息
            student_name: 学生姓名
            
        Returns:
            替换占位符后的完整 prompt
        """
        # 格式化成绩明细
        grades_text = _format_grades_for_prompt(stats.get("items", []))
        
        # 获取平均分和平均绩点
        avg_score = stats.get("averageScore")
        avg_gpa = stats.get("gpa")
        
        # 替换模板中的占位符
        prompt = prompt_template.format(
            studentName=student_name,
            averageScore=avg_score if avg_score is not None else "N/A",
            averageGpa=avg_gpa if avg_gpa is not None else "N/A",
            grades=grades_text,
        )
        
        return prompt

    def _build_local_analysis(self, *, semester: str, stats: dict, extra_prompt: str = "") -> str:
        """
        构建本地分析结果（不调用 AI 时的备用方案）
        
        Args:
            semester: 学期
            stats: 成绩统计信息
            extra_prompt: 额外的分析侧重点
            
        Returns:
            本地分析结果文本
        """
        lines = []
        lines.append(f"分析时间：{_now_str()}")
        lines.append(f"学期：{semester or '全部'}")
        
        # 统计信息
        avg_score = stats.get("averageScore")
        avg_gpa = stats.get("gpa")
        earned_credits = stats.get("earnedCredits")

        lines.append(
            f"统计：课程数={stats.get('courseCount')} 计入行数={stats.get('countedRowCount')}"
            f" 平均分={avg_score} 平均绩点={avg_gpa} 已获学分={earned_credits}"
        )
        lines.append(f"分布：{stats.get('dist')}")
        
        lines.append("Top 5：")
        for i in stats.get("top", []):
            lines.append(f"- {i['course']}：{i.get('score_str') or i.get('score')}分")
        lines.append("Bottom 5：")
        for i in stats.get("bottom", []):
            lines.append(f"- {i['course']}：{i.get('score_str') or i.get('score')}分")

        # 给一些通用建议
        lines.append("\n【建议】")
        if avg_score is not None and avg_score < 75:
            lines.append("- 先把「低分课」拉到 70+：提分性价比最高。")
        lines.append("- 把 Bottom 课程按知识点拆分成清单，每周固定复盘。")
        lines.append("- 对 Top 课程总结「有效学习方法」，迁移到弱项。")

        return "\n".join(lines)

    async def analyze_grades(self, *, semester: str, prompt_text: str, rows: list[dict]) -> str:
        """
        分析成绩（优先调用 AI，失败时使用本地分析）
        
        Args:
            semester: 学期
            prompt_text: prompt 模板或额外提示
            rows: 成绩数据
            
        Returns:
            分析结果文本
        """
        stats = _analysis_stats(aggregate_grades(rows, caliber="max"))
        
        # 如果有 prompt 模板且包含占位符，尝试调用 AI
        if prompt_text and "{" in prompt_text and "}" in prompt_text:
            try:
                student_name = await self._get_student_name()
                full_prompt = await self._build_ai_prompt(
                    prompt_template=prompt_text,
                    stats=stats,
                    student_name=student_name,
                )
                
                # 调用 AI API
                ai_result = await self._call_ai_api(full_prompt)
                if ai_result:
                    return ai_result
                    
            except Exception as e:
                logger.error(f"AI 分析失败: {str(e)}")
        
        # AI 分析失败或未配置，使用本地分析
        return self._build_local_analysis(semester=semester, stats=stats, extra_prompt=prompt_text)

    async def ai_analyze(self, *, semester: str, prompt_name: str, prompt_text: str, grades_payload: dict) -> str:
        """
        执行 AI 成绩分析并保存历史
        
        Args:
            semester: 学期
            prompt_name: 提示词名称
            prompt_text: 提示词内容
            grades_payload: 成绩数据
            
        Returns:
            分析结果文本
        """
        rows = grades_payload.get("rows") or []
        out = await self.analyze_grades(semester=semester, prompt_text=prompt_text, rows=rows)

        # 存历史
        hist = AiAnalysisHistory(
            user_id=self.user_id,
            semester=semester or "",
            prompt_name=prompt_name,
            input_json={"semester": semester, "rows_count": len(rows)},
            output_text=out,
        )
        await self.repo.add_analysis(hist)
        return out
