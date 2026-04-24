import os
import numpy as np
import pandas as pd
from tensorflow import keras
from flask import Flask, request, render_template, jsonify, send_from_directory
import joblib
from werkzeug.utils import secure_filename
from sklearn.exceptions import NotFittedError
import warnings
warnings.filterwarnings('ignore')


def validate_preprocessing_objects(preprocess_obj):
    """Validate required preprocessing artifacts and fitted state."""
    required_keys = ['tfidf', 'scaler', 'label_encoders', 'categorical_cols', 'binary_cols', 'text_cols']
    missing_keys = [key for key in required_keys if key not in preprocess_obj]
    if missing_keys:
        raise ValueError(f"Missing preprocessing keys: {', '.join(missing_keys)}")

    vectorizer = preprocess_obj['tfidf']

    # Trigger transform once to verify vectorizer + IDF state are valid.
    try:
        vectorizer.transform(["health check"])
    except NotFittedError as exc:
        raise ValueError(
            "TF-IDF vectorizer is incompatible or not fitted. "
            "This often means scikit-learn version mismatch with preprocessing.pkl."
        ) from exc

# Initialize Flask app
app = Flask(__name__)
app.config['SECRET_KEY'] = 'your-secret-key-here'
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max

# Create upload folder
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Load model and preprocessing objects
print("Loading model and preprocessing objects...")
try:
    model = keras.models.load_model('models/fake_job_detector_model.h5')
    preprocess_data = joblib.load('models/preprocessing.pkl')
    validate_preprocessing_objects(preprocess_data)
    
    tfidf = preprocess_data['tfidf']
    scaler = preprocess_data['scaler']
    label_encoders = preprocess_data['label_encoders']
    categorical_cols = preprocess_data['categorical_cols']
    binary_cols = preprocess_data['binary_cols']
    text_cols = preprocess_data['text_cols']
    
    print("Model loaded successfully!")
except Exception as e:
    print(f"Error loading model: {e}")
    model = None
    preprocess_data = None
    tfidf = None
    scaler = None
    label_encoders = None
    categorical_cols = None
    binary_cols = None
    text_cols = None

# Text cleaning function
def clean_text(text):
    """Clean text data"""
    if not isinstance(text, str):
        text = str(text)
    text = text.lower()
    text = ' '.join(text.split())
    return text

# Preprocessing function for new data
def preprocess_input(job_data):
    """Preprocess job data for prediction"""
    # Create DataFrame from input
    if isinstance(job_data, dict):
        df = pd.DataFrame([job_data])
    else:
        df = job_data.copy()
    
    # Fill missing text columns
    for col in text_cols:
        if col in df.columns:
            df[col] = df[col].fillna('').astype(str)
        else:
            df[col] = ''
    
    # Create combined text
    df['combined_text'] = (
        df['title'] + ' ' +
        df['company_profile'] + ' ' +
        df['description'] + ' ' +
        df['requirements'] + ' ' +
        df['benefits'] + ' ' +
        df['department']
    )
    df['combined_text'] = df['combined_text'].apply(clean_text)
    
    # Transform text features
    X_text = tfidf.transform(df['combined_text']).toarray()
    
    # Handle categorical columns
    X_cat = []
    for col in categorical_cols:
        if col in df.columns:
            values = df[col].fillna('missing').astype(str)
            try:
                # Try to transform with saved label encoder
                encoded = label_encoders[col].transform(values)
            except:
                # If new category, use -1
                encoded = np.full(len(values), -1)
            X_cat.append(encoded.reshape(-1, 1))
        else:
            X_cat.append(np.full((len(df), 1), -1))
    
    # Handle binary columns
    X_bin = []
    for col in binary_cols:
        if col in df.columns:
            X_bin.append(df[col].fillna(0).astype(int).values.reshape(-1, 1))
        else:
            X_bin.append(np.zeros((len(df), 1)))
    
    # Combine all features
    X_cat_bin = np.hstack(X_cat + X_bin)
    X = np.hstack([X_text, X_cat_bin])
    
    # Scale features
    X_scaled = scaler.transform(X)
    
    return X_scaled, df

# Prediction function
def predict_job_posting(job_data, threshold=0.5):
    """Make prediction for a job posting"""
    if model is None or preprocess_data is None:
        return {"error": "Model not loaded"}
    
    try:
        # Preprocess input
        X_processed, df = preprocess_input(job_data)
        
        # Make prediction
        proba = model.predict(X_processed, verbose=0)[0][0]
        prediction = 1 if proba > threshold else 0
        
        # Determine confidence
        confidence_score = max(proba, 1 - proba)
        if confidence_score > 0.8:
            confidence = "High"
        elif confidence_score > 0.6:
            confidence = "Medium"
        else:
            confidence = "Low"
        
        # Get reasons for prediction
        reasons = get_prediction_reasons(df.iloc[0], proba)
        
        return {
            'prediction': 'Fake' if prediction == 1 else 'Real',
            'probability_fake': float(proba),
            'probability_real': float(1 - proba),
            'confidence': confidence,
            'confidence_score': float(confidence_score),
            'threshold_used': threshold,
            'reasons': reasons,
            'success': True
        }
    except Exception as e:
        return {"error": str(e), "success": False}

def get_prediction_reasons(job_data, probability):
    """Generate reasons for the prediction"""
    reasons = []
    
    # Check for red flags
    if probability > 0.7:  # Likely fake
        if job_data.get('telecommuting', 0) == 1:
            reasons.append("Job is telecommuting/remote (common in fake jobs)")
        
        if job_data.get('has_company_logo', 0) == 0:
            reasons.append("No company logo provided")
        
        if job_data.get('has_questions', 0) == 0:
            reasons.append("No application questions")
        
        # Check for suspicious words in title
        suspicious_keywords = ['work from home', 'earn money', 'easy money', 
                              'no experience', 'immediate start', 'hiring now']
        title = str(job_data.get('title', '')).lower()
        for keyword in suspicious_keywords:
            if keyword in title:
                reasons.append(f"Suspicious keyword in title: '{keyword}'")
                break
    
    else:  # Likely real
        if job_data.get('has_company_logo', 0) == 1:
            reasons.append("Company logo provided")
        
        if job_data.get('has_questions', 0) == 1:
            reasons.append("Application questions present")
        
        if job_data.get('required_experience', '') not in ['', 'Not Applicable', 'No Experience']:
            reasons.append("Experience requirements specified")
    
    return reasons if reasons else ["Analysis based on multiple factors"]

# Routes
@app.route('/')
def home():
    """Home page"""
    return render_template('index.html')

@app.route('/predict', methods=['GET', 'POST'])
def predict():
    """Prediction page"""
    if request.method == 'POST':
        try:
            # Get form data
            job_data = {
                'title': request.form.get('title', ''),
                'company_profile': request.form.get('company_profile', ''),
                'description': request.form.get('description', ''),
                'requirements': request.form.get('requirements', ''),
                'benefits': request.form.get('benefits', ''),
                'department': request.form.get('department', ''),
                'employment_type': request.form.get('employment_type', ''),
                'required_experience': request.form.get('required_experience', ''),
                'required_education': request.form.get('required_education', ''),
                'industry': request.form.get('industry', ''),
                'function': request.form.get('function', ''),
                'location': request.form.get('location', ''),
                'telecommuting': 1 if request.form.get('telecommuting') == 'yes' else 0,
                'has_company_logo': 1 if request.form.get('has_company_logo') == 'yes' else 0,
                'has_questions': 1 if request.form.get('has_questions') == 'yes' else 0
            }
            
            # Get threshold from form or use default
            threshold = float(request.form.get('threshold', 0.5))
            
            # Make prediction
            result = predict_job_posting(job_data, threshold)
            
            return render_template('result.html', result=result)
            
        except Exception as e:
            return render_template('predict.html', error=f"Error: {str(e)}")
    
    return render_template('predict.html')

@app.route('/api/predict', methods=['POST'])
def api_predict():
    """API endpoint for predictions"""
    try:
        data = request.get_json()
        
        if not data:
            return jsonify({"error": "No data provided", "success": False})
        
        threshold = data.get('threshold', 0.5)
        result = predict_job_posting(data, threshold)
        
        return jsonify(result)
        
    except Exception as e:
        return jsonify({"error": str(e), "success": False})

@app.route('/api/batch_predict', methods=['POST'])
def batch_predict():
    """API endpoint for batch predictions"""
    try:
        data = request.get_json()
        
        if not data or 'jobs' not in data:
            return jsonify({"error": "No jobs data provided", "success": False})
        
        threshold = data.get('threshold', 0.5)
        results = []
        
        for job in data['jobs']:
            result = predict_job_posting(job, threshold)
            results.append(result)
        
        return jsonify({
            "results": results,
            "total_jobs": len(results),
            "fake_count": sum(1 for r in results if r.get('prediction') == 'Fake'),
            "real_count": sum(1 for r in results if r.get('prediction') == 'Real'),
            "success": True
        })
        
    except Exception as e:
        return jsonify({"error": str(e), "success": False})

@app.route('/upload_csv', methods=['POST'])
def upload_csv():
    """Handle CSV file upload for batch prediction"""
    if 'file' not in request.files:
        return render_template('predict.html', error="No file uploaded")
    
    file = request.files['file']
    
    if file.filename == '':
        return render_template('predict.html', error="No file selected")
    
    if file and file.filename.endswith('.csv'):
        filename = secure_filename(file.filename)
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(filepath)
        
        try:
            # Read CSV
            df = pd.read_csv(filepath)
            
            # Check required columns
            required_cols = text_cols + categorical_cols + binary_cols
            missing_cols = [col for col in required_cols if col not in df.columns]
            
            if missing_cols:
                return render_template('predict.html', 
                                     error=f"Missing columns in CSV: {', '.join(missing_cols)}")
            
            # Process each row
            results = []
            for _, row in df.iterrows():
                job_data = row.to_dict()
                result = predict_job_posting(job_data)
                results.append({
                    'title': job_data.get('title', ''),
                    'prediction': result.get('prediction', 'Unknown'),
                    'probability_fake': result.get('probability_fake', 0),
                    'confidence': result.get('confidence', 'Low')
                })
            
            # Create results DataFrame
            results_df = pd.DataFrame(results)
            results_csv_path = os.path.join(app.config['UPLOAD_FOLDER'], 'results.csv')
            results_df.to_csv(results_csv_path, index=False)
            
            return render_template('result.html', 
                                 batch_results=results,
                                 results_file='results.csv')
            
        except Exception as e:
            return render_template('predict.html', error=f"Error processing CSV: {str(e)}")
    
    else:
        return render_template('predict.html', error="Invalid file type. Please upload a CSV file.")

@app.route('/download/<filename>')
def download_file(filename):
    """Download file from uploads folder"""
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename, as_attachment=True)

@app.route('/health')
def health_check():
    """Health check endpoint"""
    if model is not None and preprocess_data is not None:
        return jsonify({"status": "healthy", "model_loaded": True})
    else:
        return jsonify({"status": "unhealthy", "model_loaded": False}), 503

# Error handlers
@app.errorhandler(404)
def not_found(error):
    return render_template('index.html', error="Page not found"), 404

@app.errorhandler(500)
def internal_error(error):
    return render_template('index.html', error="Internal server error"), 500

if __name__ == '__main__':
    print("\n" + "="*50)
    print("Fake Job Detector Web Application")
    print("="*50)
    print("Server starting...")
    print(f"Model loaded: {'Yes' if model is not None else 'No'}")
    print("Access the application at: http://localhost:5000")
    print("="*50)
    
    app.run(debug=True, host='0.0.0.0', port=5000)