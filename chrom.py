import os
from selenium import webdriver

options = webdriver.ChromeOptions()
options.add_argument("--start-maximized")

profile_dir = os.path.abspath("chrome-profile")
options.add_argument(f"--user-data-dir={profile_dir}")
options.add_argument("--profile-directory=Default")

driver = webdriver.Chrome(options=options)