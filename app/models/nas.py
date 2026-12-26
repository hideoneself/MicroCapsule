from sqlalchemy import Column, String, Text, Boolean, ForeignKey, CheckConstraint, DateTime
from app.database import to_cst
from app.database import Base


class Nas(Base):
    __tablename__ = 'nas_storage'
    __table_args__ = (CheckConstraint("protocol IN ('smb', 'nfs')", name='ck_nas_storage_protocol'),)
    key = Column(String(32), primary_key=True)
    app_id = Column(String(128), ForeignKey('micro_apps.app_id', ondelete='RESTRICT'), unique=True, nullable=False)
    host = Column(String(15), nullable=False)
    protocol = Column(String(4), nullable=False)
    share = Column(Text, nullable=False)
    username = Column(Text, nullable=False)
    secret = Column(Text, nullable=False)
    enabled = Column(Boolean, nullable=False)
    readonly = Column(Boolean, nullable=False)
    last_error = Column(Text, nullable=False, default='', server_default='')
    last_checked_at = Column(DateTime, nullable=True)
    last_recovered_at = Column(DateTime, nullable=True)

    def public(self):
        return {k: getattr(self,k) for k in (
            'key','app_id','host','protocol','share','username','enabled','readonly')}

    def status(self):
        result = self.public()
        result['last_error'] = self.last_error
        for key in ('last_checked_at', 'last_recovered_at'):
            value = getattr(self, key)
            result[key] = to_cst(value).isoformat() if value else None
        return result
