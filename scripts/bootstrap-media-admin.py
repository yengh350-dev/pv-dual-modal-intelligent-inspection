"""Create the first admin in an empty production database, never seed demo users."""
import getpass
import sys

sys.path.insert(0, "/app")
from sqlalchemy import select
from app.database import Base, SessionLocal, engine
from app.models import User
from app.security import hash_password


def main():
    from email_validator import validate_email
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if db.scalar(select(User.id).limit(1)) is not None:
            raise SystemExit("数据库已有账号，停止初始化；不会改写现有用户或密码。")
        email = validate_email(input("管理员邮箱: ").strip(), check_deliverability=False).normalized
        name = input("管理员名称: ").strip()
        password = getpass.getpass("管理员密码（至少 12 位）: ")
        if not 1 <= len(name) <= 80 or len(email) > 160 or len(password) < 12 or len(password.encode()) > 72:
            raise SystemExit("名称、邮箱或密码不符合要求；密码须至少 12 位且不超过 72 字节。")
        if password != getpass.getpass("再次输入密码: "):
            raise SystemExit("两次密码不一致。")
        db.add(User(name=name, email=email, password_hash=hash_password(password), role="admin"))
        db.commit()
    print("首个管理员已创建；未写入任何演示账号或任务。")


if __name__ == "__main__":
    main()
