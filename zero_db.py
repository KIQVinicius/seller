import sqlite3, pathlib
db = pathlib.Path("board/board.db")
conn = sqlite3.connect(db)
conn.execute("DELETE FROM conversations")
conn.execute("DELETE FROM cards")
conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('conversations','cards')")
conn.commit()
conn.close()
print("Zerado.")


