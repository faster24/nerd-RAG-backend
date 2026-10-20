#!/bin/bash

echo "Starting RAG Dashboard API..."
echo "=============================="

if [ ! -f .env ]; then
    echo "Error: .env file not found!"
    echo "Please copy .env.example to .env and fill in the values."
    exit 1
fi

echo "Installing dependencies..."
pip install -r requirements.txt

echo "Starting application..."
python manage.py