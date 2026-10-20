# 🤖 RAG Dashboard API

Welcome to the RAG Dashboard API! This is a FastAPI-based web service with built-in JWT authentication (users stored in MongoDB).

## 🛠️ Quick Setup (3 Easy Steps)

### Step 1: Get the Code
```bash
git clone <your-repo-url>
cd nerd_dashboard
```

### Step 2: Install Dependencies
```bash
# For beginners - use the virtual environment
python3.10 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### Step 3: Run the App
```bash
# Simple way
python manage.py

# Or with Docker (recommended)
docker-compose up --build
```

That's it! 🎉 Your API will be running at `http://localhost:8000`

## 📋 Detailed Setup Guide

### Option A: Using Docker (Easiest for Beginners)

Docker is like a "magic box" that contains everything your app needs.

1. **Install Docker** from https://docker.com

2. **Create your `.env` file**:
   - `cp .env.example .env`
   - Set `JWT_SECRET_KEY` (see "Configuring Authentication" below)

3. **Run with Docker**:
   ```bash
   docker-compose up --build
   ```

4. **Check if it's working**:
   - Open `http://localhost:8000` in your browser
   - You should see: `{"name":"NERD_Dashboard","version":"1.0.0","status":"running"}`

### Option B: Manual Setup (For Learning)

If you want to understand how everything works:

1. **Install Python 3.10** (if you don't have it)

2. **Create a virtual environment** (like a clean room for your project):
   ```bash
   python3.10 -m venv venv
   source venv/bin/activate  # Linux/Mac
   # OR on Windows: venv\Scripts\activate
   ```

3. **Install the required packages**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure authentication** (see below)

5. **Run the app**:
   ```bash
   python manage.py
   ```

## 🔐 Configuring Authentication

Authentication is handled by the API itself — no external service is needed.

- Users are stored in the MongoDB `users` collection with bcrypt-hashed passwords.
- Login returns a short-lived **access token** (`id_token` / `access_token`, 30 min) and a
  **refresh token** (7 days), both signed JWTs.
- Logout and password resets revoke every token issued before them.
- New users get the `student` role. Roles are checked against the database on every request.

### Step 1: Set a JWT secret
```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```
Put the output in `.env` as `JWT_SECRET_KEY=...`. The app refuses to start without it.
Changing it logs everyone out.

### Step 2: Create the first admin
```bash
python scripts/create_admin.py admin@example.com 'StrongPassword123' --name "Admin"
```
Admins can then change other users' roles with `PUT /api/v1/auth/users/{uid}/role`.

### Password reset
Email delivery is not implemented yet. `POST /api/v1/auth/password-reset` writes the reset
code to the **server log**; submit it to `POST /api/v1/auth/password-reset/confirm` as `oob_code`.

### Example `.env`
```bash
# App settings
APP_NAME=NERD Dashboard
DEBUG=True

# Server
HOST=0.0.0.0
PORT=8000

# Authentication
JWT_SECRET_KEY=your-generated-secret
JWT_ACCESS_TOKEN_EXPIRE_MINUTES=30
JWT_REFRESH_TOKEN_EXPIRE_DAYS=7

# CORS
ALLOWED_ORIGINS_STR=http://localhost:3000,http://localhost:5173

# Redis (Caching)
REDIS_HOST=localhost
REDIS_PORT=6379

# MongoDB (Atlas, or local via the mongodb/mongodb-atlas-local Docker image)
MONGODB_URI=mongodb+srv://<username>:<password>@cluster.mongodb.net/
MONGODB_DB_NAME=rag_dashboard
MONGODB_COLLECTION_NAME=documents
MONGODB_VECTOR_INDEX_NAME=vector_index

# OpenRouter (AI tutor chat) - get a key at https://openrouter.ai/keys
OPENROUTER_API_KEY=your-openrouter-api-key
OPENROUTER_MODEL=minimax/minimax-m3.1-flash:free
```

## 🧪 Testing Your API

### Using the Web Interface (Easiest)
1. Open `http://localhost:8000/docs` in your browser
2. You'll see all available API endpoints with Swagger UI
3. Click on any endpoint to test it
4. Click "Try it out" and fill in the data

### Using Command Line
```bash
# Test if API is running
curl http://localhost:8000/

# Register a new user
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"test@example.com","password":"password123"}'

# Login
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"test@example.com","password":"password123"}'
```

## 📚 Learning Resources

- **FastAPI Docs**: https://fastapi.tiangolo.com/
- **PyJWT**: https://pyjwt.readthedocs.io/
- **Python Virtual Environments**: https://docs.python.org/3/tutorial/venv.html
- **Docker Basics**: https://docker.com/get-started
- **Pydantic v2**: https://docs.pydantic.dev/latest/
- **LangChain**: https://python.langchain.com/
- **OpenRouter API**: https://openrouter.ai/docs
- **MongoDB Atlas Vector Search**: https://www.mongodb.com/products/platform/atlas-vector-search

## 🤝 Contributing

1. Create a new branch for your changes
2. Make your changes
3. Test everything works
4. Create a pull request

## 📄 License

This project is licensed under the MIT License - see LICENSE file for details.

---

**Need help?** Check the `/docs` endpoint for interactive API documentation!
