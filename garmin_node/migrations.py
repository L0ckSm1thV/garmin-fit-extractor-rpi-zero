from .database import Database
def migrate(path):
 db=Database(path); db.migrate(); return db
