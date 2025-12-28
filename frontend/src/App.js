import React, { useState, useEffect, useRef } from 'react';
import { motion, useInView, AnimatePresence } from 'framer-motion';
import {
  Github, Linkedin, Mail, ExternalLink, Moon, Sun, Code2, Cpu, Wifi, 
  Shield, Brain, Terminal, ChevronDown, Star, GitFork, Users, Folder,
  Zap, Globe, Lock, Sparkles, ArrowRight, Menu, X, Heart
} from 'lucide-react';

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL || '';

// Animated Counter Component
const AnimatedCounter = ({ end, duration = 2000 }) => {
  const [count, setCount] = useState(0);
  const ref = useRef(null);
  const isInView = useInView(ref, { once: true });
  
  useEffect(() => {
    if (isInView) {
      let startTime;
      const animate = (currentTime) => {
        if (!startTime) startTime = currentTime;
        const progress = Math.min((currentTime - startTime) / duration, 1);
        setCount(Math.floor(progress * end));
        if (progress < 1) requestAnimationFrame(animate);
      };
      requestAnimationFrame(animate);
    }
  }, [isInView, end, duration]);
  
  return <span ref={ref}>{count}</span>;
};

// 3D Icon Component
const Icon3D = ({ icon: IconComponent, color = 'cyan', size = 'md' }) => {
  const sizeClasses = {
    sm: 'w-8 h-8',
    md: 'w-12 h-12',
    lg: 'w-16 h-16',
    xl: 'w-20 h-20'
  };
  
  const colorClasses = {
    cyan: 'from-cyan-400 to-cyan-600',
    violet: 'from-violet-400 to-violet-600',
    pink: 'from-pink-400 to-pink-600',
    blue: 'from-blue-400 to-blue-600'
  };
  
  return (
    <div className={`${sizeClasses[size]} relative float-animation`}>
      <div className={`absolute inset-0 bg-gradient-to-br ${colorClasses[color]} rounded-xl opacity-20 blur-xl`}></div>
      <div className={`relative bg-gradient-to-br ${colorClasses[color]} rounded-xl p-3 shadow-lg transform hover:scale-110 transition-transform duration-300`}>
        <IconComponent className="w-full h-full text-white" />
      </div>
    </div>
  );
};

// Particle Background Component
const ParticleBackground = () => {
  const particles = React.useMemo(() => {
    return [...Array(50)].map((_, i) => ({
      id: i,
      left: (i * 2.1 + 3.7) % 100,
      top: (i * 1.7 + 2.3) % 100,
      duration: 5 + (i % 10),
      delay: (i * 0.1) % 5
    }));
  }, []);

  return (
    <div className="fixed inset-0 overflow-hidden pointer-events-none z-0">
      {particles.map((particle) => (
        <div
          key={particle.id}
          className="absolute w-1 h-1 bg-cyan-500 rounded-full opacity-20"
          style={{
            left: `${particle.left}%`,
            top: `${particle.top}%`,
            animation: `float ${particle.duration}s ease-in-out infinite`,
            animationDelay: `${particle.delay}s`
          }}
        />
      ))}
    </div>
  );
};

// Navigation Component
const Navigation = ({ isDark, toggleTheme, activeSection }) => {
  const [isScrolled, setIsScrolled] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  
  useEffect(() => {
    const handleScroll = () => setIsScrolled(window.scrollY > 50);
    window.addEventListener('scroll', handleScroll);
    return () => window.removeEventListener('scroll', handleScroll);
  }, []);
  
  const navItems = ['Home', 'About', 'Skills', 'Projects', 'Contribute', 'Contact'];
  
  return (
    <motion.nav
      initial={{ y: -100 }}
      animate={{ y: 0 }}
      className={`fixed top-0 left-0 right-0 z-50 transition-all duration-300 ${
        isScrolled ? 'bg-dark-bg/90 backdrop-blur-lg border-b border-dark-border' : ''
      }`}
    >
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div className="flex items-center justify-between h-16">
          <motion.a
            href="#home"
            className="text-xl font-bold gradient-text"
            whileHover={{ scale: 1.05 }}
          >
            @zacode123
          </motion.a>
          
          {/* Desktop Navigation */}
          <div className="hidden md:flex items-center space-x-8">
            {navItems.map((item) => (
              <a
                key={item}
                href={`#${item.toLowerCase()}`}
                className={`text-sm font-medium transition-colors duration-300 hover:text-cyan-400 ${
                  activeSection === item.toLowerCase() ? 'text-cyan-400' : 'text-gray-400'
                }`}
              >
                {item}
              </a>
            ))}
            <button
              onClick={toggleTheme}
              className="p-2 rounded-lg bg-dark-card border border-dark-border hover:border-cyan-500/50 transition-colors"
              data-testid="theme-toggle"
            >
              {isDark ? <Sun className="w-5 h-5 text-yellow-400" /> : <Moon className="w-5 h-5 text-violet-400" />}
            </button>
          </div>
          
          {/* Mobile Menu Button */}
          <button
            className="md:hidden p-2"
            onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
            data-testid="mobile-menu-toggle"
          >
            {mobileMenuOpen ? <X className="w-6 h-6" /> : <Menu className="w-6 h-6" />}
          </button>
        </div>
      </div>
      
      {/* Mobile Menu */}
      <AnimatePresence>
        {mobileMenuOpen && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: 'auto' }}
            exit={{ opacity: 0, height: 0 }}
            className="md:hidden bg-dark-bg/95 backdrop-blur-lg border-b border-dark-border"
          >
            <div className="px-4 py-4 space-y-2">
              {navItems.map((item) => (
                <a
                  key={item}
                  href={`#${item.toLowerCase()}`}
                  onClick={() => setMobileMenuOpen(false)}
                  className="block py-2 text-gray-400 hover:text-cyan-400 transition-colors"
                >
                  {item}
                </a>
              ))}
              <button
                onClick={toggleTheme}
                className="w-full py-2 text-left text-gray-400 hover:text-cyan-400 transition-colors flex items-center gap-2"
              >
                {isDark ? <Sun className="w-5 h-5" /> : <Moon className="w-5 h-5" />}
                {isDark ? 'Light Mode' : 'Dark Mode'}
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </motion.nav>
  );
};

// Hero Section
const HeroSection = () => {
  return (
    <section id="home" className="min-h-screen flex items-center justify-center relative cyber-grid pt-16">
      <div className="absolute inset-0 bg-gradient-radial from-cyan-900/10 via-transparent to-transparent"></div>
      
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-20 relative z-10">
        <motion.div
          initial={{ opacity: 0, y: 50 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.8 }}
          className="text-center"
        >
          <motion.div
            initial={{ scale: 0 }}
            animate={{ scale: 1 }}
            transition={{ delay: 0.2, type: 'spring', stiffness: 200 }}
            className="mb-8 inline-block"
          >
            <div className="relative">
              <div className="w-32 h-32 mx-auto rounded-full bg-gradient-to-br from-cyan-500 via-violet-500 to-pink-500 p-1 pulse-glow">
                <div className="w-full h-full rounded-full bg-dark-bg flex items-center justify-center">
                  <Cpu className="w-16 h-16 text-cyan-400" />
                </div>
              </div>
              <div className="absolute -top-2 -right-2 w-8 h-8 bg-gradient-to-br from-green-400 to-emerald-500 rounded-full flex items-center justify-center animate-bounce">
                <Sparkles className="w-4 h-4 text-white" />
              </div>
            </div>
          </motion.div>
          
          <motion.p
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ delay: 0.4 }}
            className="text-cyan-400 font-mono text-sm mb-4"
          >
            {'<hello world />'}
          </motion.p>
          
          <motion.h1
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.5 }}
            className="text-4xl sm:text-5xl md:text-6xl lg:text-7xl font-bold mb-4"
          >
            <span className="text-white">I'm </span>
            <span className="gradient-text">Zahid Arman Ahmed</span>
          </motion.h1>
          
          <motion.p
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.6 }}
            className="text-gray-400 text-lg sm:text-xl md:text-2xl mb-6 font-mono"
          >
            @zacode123
          </motion.p>
          
          <motion.p
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.7 }}
            className="text-lg sm:text-xl text-gray-300 max-w-3xl mx-auto mb-12"
          >
            <span className="text-cyan-400">{'"'}</span>
            Embedded Innovator bridging AI and IoT — from microcontrollers to the cloud.
            <span className="text-violet-400">{'"'}</span>
          </motion.p>
          
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.8 }}
            className="flex flex-col sm:flex-row gap-4 justify-center items-center"
          >
            <a
              href="#projects"
              className="glow-button px-8 py-4 bg-gradient-to-r from-cyan-500 to-violet-500 rounded-lg font-semibold text-white hover:shadow-lg hover:shadow-cyan-500/30 transition-all duration-300 flex items-center gap-2"
              data-testid="view-projects-btn"
            >
              View My Projects
              <ArrowRight className="w-5 h-5" />
            </a>
            <a
              href="https://github.com/zacode123"
              target="_blank"
              rel="noopener noreferrer"
              className="px-8 py-4 border border-cyan-500/50 rounded-lg font-semibold text-cyan-400 hover:bg-cyan-500/10 transition-all duration-300 flex items-center gap-2 neon-border"
              data-testid="github-profile-btn"
            >
              <Github className="w-5 h-5" />
              GitHub Profile
            </a>
          </motion.div>
        </motion.div>
        
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ delay: 1.2 }}
          className="absolute bottom-10 left-1/2 transform -translate-x-1/2"
        >
          <a href="#about" className="flex flex-col items-center text-gray-500 hover:text-cyan-400 transition-colors">
            <span className="text-sm mb-2">Scroll Down</span>
            <ChevronDown className="w-6 h-6 animate-bounce" />
          </a>
        </motion.div>
      </div>
    </section>
  );
};

// About Section
const AboutSection = () => {
  const ref = useRef(null);
  const isInView = useInView(ref, { once: true, margin: "-100px" });
  
  return (
    <section id="about" className="py-20 relative" ref={ref}>
      <div className="section-divider mb-20"></div>
      
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <motion.div
          initial={{ opacity: 0, y: 50 }}
          animate={isInView ? { opacity: 1, y: 0 } : {}}
          transition={{ duration: 0.6 }}
          className="text-center mb-16"
        >
          <h2 className="text-3xl sm:text-4xl md:text-5xl font-bold mb-4">
            <span className="gradient-text">About Me</span>
          </h2>
          <p className="text-gray-400 max-w-2xl mx-auto">
            Passionate about connecting the physical and digital worlds through smart firmware and AI
          </p>
        </motion.div>
        
        <div className="grid lg:grid-cols-2 gap-12 items-center">
          <motion.div
            initial={{ opacity: 0, x: -50 }}
            animate={isInView ? { opacity: 1, x: 0 } : {}}
            transition={{ duration: 0.6, delay: 0.2 }}
            className="space-y-6"
          >
            <div className="flex items-start gap-4">
              <Icon3D icon={Brain} color="cyan" size="md" />
              <div>
                <h3 className="text-xl font-semibold text-white mb-2">Who I Am</h3>
                <p className="text-gray-400 leading-relaxed">
                  Hi, I{"'"}m <span className="text-cyan-400 font-semibold">Zahid Arman Ahmed</span>, known online as <span className="text-violet-400 font-mono">@zacode123</span>. I{"'"}m an embedded systems and IoT developer passionate about connecting the physical and digital worlds through smart firmware and AI.
                </p>
              </div>
            </div>
            
            <div className="flex items-start gap-4">
              <Icon3D icon={Cpu} color="violet" size="md" />
              <div>
                <h3 className="text-xl font-semibold text-white mb-2">What I Do</h3>
                <p className="text-gray-400 leading-relaxed">
                  My work focuses on pushing microcontrollers beyond limits — enabling them to think, communicate, and learn through integrations with modern AI like Google Gemini.
                </p>
              </div>
            </div>
            
            <div className="flex items-start gap-4">
              <Icon3D icon={Zap} color="pink" size="md" />
              <div>
                <h3 className="text-xl font-semibold text-white mb-2">What Drives Me</h3>
                <p className="text-gray-400 leading-relaxed">
                  I{"'"}m driven by curiosity, creativity, and hands-on engineering — crafting solutions that merge embedded intelligence, connectivity, and security.
                </p>
              </div>
            </div>
          </motion.div>
          
          <motion.div
            initial={{ opacity: 0, x: 50 }}
            animate={isInView ? { opacity: 1, x: 0 } : {}}
            transition={{ duration: 0.6, delay: 0.4 }}
            className="relative"
          >
            <div className="absolute inset-0 bg-gradient-to-br from-cyan-500/20 to-violet-500/20 rounded-2xl blur-3xl"></div>
            <div className="relative bg-dark-card border border-dark-border rounded-2xl p-8 neon-border">
              <div className="grid grid-cols-2 gap-6">
                <div className="text-center p-4 bg-dark-bg/50 rounded-xl">
                  <Code2 className="w-8 h-8 text-cyan-400 mx-auto mb-2" />
                  <h4 className="text-2xl font-bold text-white">5+</h4>
                  <p className="text-gray-500 text-sm">Programming Languages</p>
                </div>
                <div className="text-center p-4 bg-dark-bg/50 rounded-xl">
                  <Folder className="w-8 h-8 text-violet-400 mx-auto mb-2" />
                  <h4 className="text-2xl font-bold text-white">10+</h4>
                  <p className="text-gray-500 text-sm">Projects Built</p>
                </div>
                <div className="text-center p-4 bg-dark-bg/50 rounded-xl">
                  <Wifi className="w-8 h-8 text-pink-400 mx-auto mb-2" />
                  <h4 className="text-2xl font-bold text-white">IoT</h4>
                  <p className="text-gray-500 text-sm">Specialist</p>
                </div>
                <div className="text-center p-4 bg-dark-bg/50 rounded-xl">
                  <Brain className="w-8 h-8 text-blue-400 mx-auto mb-2" />
                  <h4 className="text-2xl font-bold text-white">AI</h4>
                  <p className="text-gray-500 text-sm">Integrator</p>
                </div>
              </div>
              
              <div className="mt-6 p-4 bg-gradient-to-r from-cyan-500/10 to-violet-500/10 rounded-xl border border-cyan-500/20">
                <p className="text-gray-300 text-sm font-mono text-center">
                  <span className="text-cyan-400">&lt;</span>
                  <span className="text-white">Embedded</span>
                  <span className="text-cyan-400">&gt;</span>
                  <span className="text-violet-400"> + </span>
                  <span className="text-cyan-400">&lt;</span>
                  <span className="text-white">AI</span>
                  <span className="text-cyan-400">&gt;</span>
                  <span className="text-violet-400"> = </span>
                  <span className="text-pink-400">Innovation</span>
                </p>
              </div>
            </div>
          </motion.div>
        </div>
      </div>
    </section>
  );
};

// Skills Section
const SkillsSection = () => {
  const ref = useRef(null);
  const isInView = useInView(ref, { once: true, margin: "-100px" });
  
  const skillCategories = [
    {
      title: "Programming Languages",
      icon: Code2,
      color: "cyan",
      skills: ["C", "C++", "Python", "JavaScript", "TypeScript"]
    },
    {
      title: "Frameworks & Tools",
      icon: Terminal,
      color: "violet",
      skills: ["ESP-IDF", "Arduino Core", "PlatformIO", "Arduino-CLI", "GitHub Actions"]
    },
    {
      title: "Expertise Areas",
      icon: Cpu,
      color: "pink",
      skills: ["Embedded Systems", "IoT", "BLE HID Devices", "Wi-Fi Communication", "AI Integration", "Network Security"]
    },
    {
      title: "Other Interests",
      icon: Globe,
      color: "blue",
      skills: ["Front-end Experimentation", "Firmware Automation", "AI-assisted Microcontrollers"]
    }
  ];
  
  return (
    <section id="skills" className="py-20 relative" ref={ref}>
      <div className="section-divider mb-20"></div>
      
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <motion.div
          initial={{ opacity: 0, y: 50 }}
          animate={isInView ? { opacity: 1, y: 0 } : {}}
          transition={{ duration: 0.6 }}
          className="text-center mb-16"
        >
          <h2 className="text-3xl sm:text-4xl md:text-5xl font-bold mb-4">
            <span className="gradient-text">Skills & Expertise</span>
          </h2>
          <p className="text-gray-400 max-w-2xl mx-auto">
            Technologies and tools I use to bring ideas to life
          </p>
        </motion.div>
        
        <div className="grid md:grid-cols-2 gap-8">
          {skillCategories.map((category, index) => (
            <motion.div
              key={category.title}
              initial={{ opacity: 0, y: 30 }}
              animate={isInView ? { opacity: 1, y: 0 } : {}}
              transition={{ duration: 0.5, delay: index * 0.1 }}
              className="card-3d bg-dark-card border border-dark-border rounded-2xl p-6 hover:border-cyan-500/30 transition-colors"
            >
              <div className="flex items-center gap-4 mb-6">
                <Icon3D icon={category.icon} color={category.color} size="md" />
                <h3 className="text-xl font-semibold text-white">{category.title}</h3>
              </div>
              
              <div className="flex flex-wrap gap-3">
                {category.skills.map((skill) => (
                  <span
                    key={skill}
                    className="tech-tag px-4 py-2 rounded-lg text-sm font-medium text-gray-300"
                  >
                    {skill}
                  </span>
                ))}
              </div>
            </motion.div>
          ))}
        </div>
      </div>
    </section>
  );
};

// Projects Section
const ProjectsSection = () => {
  const ref = useRef(null);
  const isInView = useInView(ref, { once: true, margin: "-100px" });
  const [repoStats, setRepoStats] = useState({});
  
  const projects = [
    {
      title: "Gemini_AI",
      description: "A C++ library for ESP8266/ESP32 that connects directly to Google Gemini AI via Wi-Fi. Enables microcontrollers to perform intelligent interactions using natural language — bridging embedded systems and AI.",
      github: "https://github.com/zacode123/Gemini_AI",
      repoName: "Gemini_AI",
      tags: ["C++", "ESP-IDF", "AI", "Wi-Fi", "IoT"],
      icon: Brain,
      color: "from-cyan-500 to-blue-500"
    },
    {
      title: "Wi-ATTACK",
      description: "A Wi-Fi penetration testing toolkit built in C for ESP boards. Designed for ethical hacking and research, offering packet-level control and wireless security analysis.",
      github: "https://github.com/zacode123/Wi-ATTACK",
      repoName: "Wi-ATTACK",
      tags: ["C", "ESP32", "Security", "Wi-Fi", "Networking"],
      icon: Shield,
      color: "from-violet-500 to-purple-500"
    },
    {
      title: "MeowViewer",
      description: "A TypeScript-based visualization tool that demonstrates clean, modern UI logic and data rendering — blending creativity with technical structure.",
      github: "https://github.com/zacode123/MeowViewer",
      repoName: "MeowViewer",
      tags: ["TypeScript", "React", "UI/UX", "Visualization"],
      icon: Globe,
      color: "from-pink-500 to-rose-500"
    },
    {
      title: "Alarm-Math",
      description: "A TypeScript app that turns waking up into a puzzle. You must solve math problems to disable the alarm — merging productivity with gamified logic.",
      github: "https://github.com/zacode123/Alarm-math",
      repoName: "Alarm-math",
      tags: ["TypeScript", "App", "Productivity", "Gamification"],
      icon: Zap,
      color: "from-amber-500 to-orange-500"
    }
  ];
  
  useEffect(() => {
    const fetchStats = async () => {
      const stats = {};
      for (const project of projects) {
        try {
          const response = await fetch(`${BACKEND_URL}/api/github/repos/${project.repoName}`);
          if (response.ok) {
            stats[project.repoName] = await response.json();
          }
        } catch (error) {
          console.error(`Error fetching stats for ${project.repoName}:`, error);
        }
      }
      setRepoStats(stats);
    };
    
    fetchStats();
  }, []);
  
  return (
    <section id="projects" className="py-20 relative" ref={ref}>
      <div className="section-divider mb-20"></div>
      
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <motion.div
          initial={{ opacity: 0, y: 50 }}
          animate={isInView ? { opacity: 1, y: 0 } : {}}
          transition={{ duration: 0.6 }}
          className="text-center mb-16"
        >
          <h2 className="text-3xl sm:text-4xl md:text-5xl font-bold mb-4">
            <span className="gradient-text">Featured Projects</span>
          </h2>
          <p className="text-gray-400 max-w-2xl mx-auto">
            Showcasing my journey in embedded systems, IoT, and AI integration
          </p>
        </motion.div>
        
        <div className="grid md:grid-cols-2 gap-8">
          {projects.map((project, index) => (
            <motion.div
              key={project.title}
              initial={{ opacity: 0, y: 30 }}
              animate={isInView ? { opacity: 1, y: 0 } : {}}
              transition={{ duration: 0.5, delay: index * 0.15 }}
              className="card-3d group"
              data-testid={`project-card-${project.repoName}`}
            >
              <div className="relative bg-dark-card border border-dark-border rounded-2xl overflow-hidden hover:border-cyan-500/30 transition-all duration-300">
                <div className={`absolute top-0 left-0 right-0 h-1 bg-gradient-to-r ${project.color}`}></div>
                
                <div className="p-6">
                  <div className="flex items-start justify-between mb-4">
                    <div className="flex items-center gap-3">
                      <div className={`p-3 rounded-xl bg-gradient-to-br ${project.color} shadow-lg`}>
                        <project.icon className="w-6 h-6 text-white" />
                      </div>
                      <div>
                        <h3 className="text-xl font-bold text-white group-hover:text-cyan-400 transition-colors">
                          {project.title}
                        </h3>
                        {repoStats[project.repoName] && (
                          <div className="flex items-center gap-3 text-sm text-gray-500 mt-1">
                            <span className="flex items-center gap-1">
                              <Star className="w-4 h-4 text-yellow-500" />
                              {repoStats[project.repoName].stars}
                            </span>
                            <span className="flex items-center gap-1">
                              <GitFork className="w-4 h-4 text-cyan-500" />
                              {repoStats[project.repoName].forks}
                            </span>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                  
                  <p className="text-gray-400 mb-6 leading-relaxed">
                    {project.description}
                  </p>
                  
                  <div className="flex flex-wrap gap-2 mb-6">
                    {project.tags.map((tag) => (
                      <span
                        key={tag}
                        className="tech-tag px-3 py-1 rounded-full text-xs font-medium text-gray-300"
                      >
                        {tag}
                      </span>
                    ))}
                  </div>
                  
                  <a
                    href={project.github}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="glow-button inline-flex items-center gap-2 px-6 py-3 bg-gradient-to-r from-cyan-500/10 to-violet-500/10 border border-cyan-500/30 rounded-lg text-cyan-400 font-medium hover:border-cyan-500 transition-all duration-300"
                    data-testid={`view-github-${project.repoName}`}
                  >
                    <Github className="w-5 h-5" />
                    View on GitHub
                    <ExternalLink className="w-4 h-4" />
                  </a>
                </div>
              </div>
            </motion.div>
          ))}
        </div>
      </div>
    </section>
  );
};

// Star & Contribute Section
const ContributeSection = () => {
  const ref = useRef(null);
  const isInView = useInView(ref, { once: true, margin: "-100px" });
  const [githubStats, setGithubStats] = useState({ total_stars: 0, total_forks: 0, followers: 0, public_repos: 0 });
  
  useEffect(() => {
    const fetchStats = async () => {
      try {
        const response = await fetch(`${BACKEND_URL}/api/github/stats`);
        if (response.ok) {
          const data = await response.json();
          setGithubStats(data);
        }
      } catch (error) {
        console.error('Error fetching GitHub stats:', error);
      }
    };
    
    fetchStats();
  }, []);
  
  return (
    <section id="contribute" className="py-20 relative" ref={ref}>
      <div className="section-divider mb-20"></div>
      
      <div className="max-w-5xl mx-auto px-4 sm:px-6 lg:px-8">
        <motion.div
          initial={{ opacity: 0, y: 50 }}
          animate={isInView ? { opacity: 1, y: 0 } : {}}
          transition={{ duration: 0.6 }}
          className="relative"
        >
          <div className="absolute inset-0 bg-gradient-to-br from-cyan-500/10 via-violet-500/10 to-pink-500/10 rounded-3xl blur-3xl"></div>
          
          <div className="relative bg-dark-card border border-dark-border rounded-3xl overflow-hidden">
            <div className="absolute top-0 left-0 right-0 h-1 bg-gradient-to-r from-cyan-500 via-violet-500 to-pink-500"></div>
            
            <div className="p-8 md:p-12 text-center">
              <motion.div
                initial={{ scale: 0 }}
                animate={isInView ? { scale: 1 } : {}}
                transition={{ delay: 0.3, type: 'spring', stiffness: 200 }}
                className="inline-flex items-center justify-center w-20 h-20 mb-8 rounded-full bg-gradient-to-br from-yellow-400 to-amber-500 pulse-glow"
              >
                <Star className="w-10 h-10 text-white" fill="white" />
              </motion.div>
              
              <h2 className="text-3xl sm:text-4xl md:text-5xl font-bold mb-4">
                <span className="gradient-text">Support My Open Source Work</span>
              </h2>
              
              <p className="text-gray-400 text-lg max-w-2xl mx-auto mb-8 leading-relaxed">
                Open source keeps innovation alive — every star, fork, and pull request helps projects grow. If you find my work useful, please <span className="text-yellow-400 font-semibold">⭐ star a repository</span> or <span className="text-cyan-400 font-semibold">contribute</span> on GitHub to help expand the world of embedded AI and IoT.
              </p>
              
              {/* Animated Stats */}
              <div className="grid grid-cols-2 md:grid-cols-4 gap-6 mb-10">
                <div className="p-4 bg-dark-bg/50 rounded-xl border border-dark-border">
                  <Star className="w-6 h-6 text-yellow-400 mx-auto mb-2" />
                  <div className="text-3xl font-bold text-white">
                    <AnimatedCounter end={githubStats.total_stars} />
                  </div>
                  <p className="text-gray-500 text-sm">Total Stars</p>
                </div>
                <div className="p-4 bg-dark-bg/50 rounded-xl border border-dark-border">
                  <GitFork className="w-6 h-6 text-cyan-400 mx-auto mb-2" />
                  <div className="text-3xl font-bold text-white">
                    <AnimatedCounter end={githubStats.total_forks} />
                  </div>
                  <p className="text-gray-500 text-sm">Total Forks</p>
                </div>
                <div className="p-4 bg-dark-bg/50 rounded-xl border border-dark-border">
                  <Users className="w-6 h-6 text-violet-400 mx-auto mb-2" />
                  <div className="text-3xl font-bold text-white">
                    <AnimatedCounter end={githubStats.followers} />
                  </div>
                  <p className="text-gray-500 text-sm">Followers</p>
                </div>
                <div className="p-4 bg-dark-bg/50 rounded-xl border border-dark-border">
                  <Folder className="w-6 h-6 text-pink-400 mx-auto mb-2" />
                  <div className="text-3xl font-bold text-white">
                    <AnimatedCounter end={githubStats.public_repos} />
                  </div>
                  <p className="text-gray-500 text-sm">Repositories</p>
                </div>
              </div>
              
              <a
                href="https://github.com/zacode123"
                target="_blank"
                rel="noopener noreferrer"
                className="glow-button inline-flex items-center gap-3 px-8 py-4 bg-gradient-to-r from-yellow-500 to-amber-500 rounded-xl font-bold text-white text-lg hover:shadow-lg hover:shadow-yellow-500/30 transition-all duration-300"
                data-testid="star-github-btn"
              >
                <Star className="w-6 h-6" fill="white" />
                ⭐ Visit My GitHub
                <ExternalLink className="w-5 h-5" />
              </a>
            </div>
          </div>
        </motion.div>
      </div>
    </section>
  );
};

// Contact Section
const ContactSection = () => {
  const ref = useRef(null);
  const isInView = useInView(ref, { once: true, margin: "-100px" });
  const [formData, setFormData] = useState({ name: '', email: '', message: '' });
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [submitStatus, setSubmitStatus] = useState(null);
  
  const handleSubmit = async (e) => {
    e.preventDefault();
    setIsSubmitting(true);
    
    try {
      const response = await fetch(`${BACKEND_URL}/api/contact`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(formData)
      });
      
      if (response.ok) {
        setSubmitStatus('success');
        setFormData({ name: '', email: '', message: '' });
      } else {
        setSubmitStatus('error');
      }
    } catch (error) {
      setSubmitStatus('error');
    }
    
    setIsSubmitting(false);
    setTimeout(() => setSubmitStatus(null), 5000);
  };
  
  const socialLinks = [
    {
      name: 'GitHub',
      icon: Github,
      url: 'https://github.com/zacode123',
      color: 'hover:text-gray-100 hover:border-gray-100'
    },
    {
      name: 'LinkedIn',
      icon: Linkedin,
      url: '#',
      color: 'hover:text-blue-400 hover:border-blue-400',
      placeholder: true
    },
    {
      name: 'Email',
      icon: Mail,
      url: '#',
      color: 'hover:text-red-400 hover:border-red-400',
      placeholder: true
    }
  ];
  
  return (
    <section id="contact" className="py-20 relative" ref={ref}>
      <div className="section-divider mb-20"></div>
      
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <motion.div
          initial={{ opacity: 0, y: 50 }}
          animate={isInView ? { opacity: 1, y: 0 } : {}}
          transition={{ duration: 0.6 }}
          className="text-center mb-16"
        >
          <h2 className="text-3xl sm:text-4xl md:text-5xl font-bold mb-4">
            <span className="gradient-text">Get In Touch</span>
          </h2>
          <p className="text-gray-400 max-w-2xl mx-auto">
            Have a question or want to collaborate? Feel free to reach out!
          </p>
        </motion.div>
        
        <div className="grid lg:grid-cols-2 gap-12">
          {/* Contact Form */}
          <motion.div
            initial={{ opacity: 0, x: -50 }}
            animate={isInView ? { opacity: 1, x: 0 } : {}}
            transition={{ duration: 0.6, delay: 0.2 }}
          >
            <form onSubmit={handleSubmit} className="space-y-6" data-testid="contact-form">
              <div>
                <label className="block text-gray-300 font-medium mb-2">Name</label>
                <input
                  type="text"
                  value={formData.name}
                  onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                  required
                  className="w-full px-4 py-3 bg-dark-card border border-dark-border rounded-xl text-white placeholder-gray-500 focus:border-cyan-500 focus:outline-none focus:ring-1 focus:ring-cyan-500 transition-colors"
                  placeholder="Your name"
                  data-testid="contact-name"
                />
              </div>
              
              <div>
                <label className="block text-gray-300 font-medium mb-2">Email</label>
                <input
                  type="email"
                  value={formData.email}
                  onChange={(e) => setFormData({ ...formData, email: e.target.value })}
                  required
                  className="w-full px-4 py-3 bg-dark-card border border-dark-border rounded-xl text-white placeholder-gray-500 focus:border-cyan-500 focus:outline-none focus:ring-1 focus:ring-cyan-500 transition-colors"
                  placeholder="your@email.com"
                  data-testid="contact-email"
                />
              </div>
              
              <div>
                <label className="block text-gray-300 font-medium mb-2">Message</label>
                <textarea
                  value={formData.message}
                  onChange={(e) => setFormData({ ...formData, message: e.target.value })}
                  required
                  rows={5}
                  className="w-full px-4 py-3 bg-dark-card border border-dark-border rounded-xl text-white placeholder-gray-500 focus:border-cyan-500 focus:outline-none focus:ring-1 focus:ring-cyan-500 transition-colors resize-none"
                  placeholder="Your message..."
                  data-testid="contact-message"
                />
              </div>
              
              <button
                type="submit"
                disabled={isSubmitting}
                className="glow-button w-full px-8 py-4 bg-gradient-to-r from-cyan-500 to-violet-500 rounded-xl font-semibold text-white hover:shadow-lg hover:shadow-cyan-500/30 transition-all duration-300 disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
                data-testid="contact-submit"
              >
                {isSubmitting ? (
                  <>
                    <div className="w-5 h-5 border-2 border-white/30 border-t-white rounded-full animate-spin"></div>
                    Sending...
                  </>
                ) : (
                  <>
                    Send Message
                    <ArrowRight className="w-5 h-5" />
                  </>
                )}
              </button>
              
              {submitStatus === 'success' && (
                <motion.p
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  className="text-green-400 text-center"
                >
                  Message sent successfully! I'll get back to you soon.
                </motion.p>
              )}
              
              {submitStatus === 'error' && (
                <motion.p
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  className="text-red-400 text-center"
                >
                  Something went wrong. Please try again later.
                </motion.p>
              )}
            </form>
          </motion.div>
          
          {/* Social Links & Info */}
          <motion.div
            initial={{ opacity: 0, x: 50 }}
            animate={isInView ? { opacity: 1, x: 0 } : {}}
            transition={{ duration: 0.6, delay: 0.4 }}
            className="space-y-8"
          >
            <div className="bg-dark-card border border-dark-border rounded-2xl p-8 neon-border">
              <h3 className="text-2xl font-bold text-white mb-6">Connect With Me</h3>
              
              <div className="space-y-4">
                {socialLinks.map((link) => (
                  <a
                    key={link.name}
                    href={link.url}
                    target={link.placeholder ? undefined : "_blank"}
                    rel={link.placeholder ? undefined : "noopener noreferrer"}
                    className={`flex items-center gap-4 p-4 bg-dark-bg/50 border border-dark-border rounded-xl text-gray-400 transition-all duration-300 ${link.color} ${link.placeholder ? 'opacity-50 cursor-not-allowed' : ''}`}
                    data-testid={`social-${link.name.toLowerCase()}`}
                  >
                    <link.icon className="w-6 h-6" />
                    <span className="font-medium">
                      {link.placeholder ? `${link.name} (Coming Soon)` : link.name}
                    </span>
                    {!link.placeholder && <ExternalLink className="w-4 h-4 ml-auto" />}
                  </a>
                ))}
              </div>
            </div>
            
            <div className="bg-gradient-to-br from-cyan-500/10 to-violet-500/10 border border-cyan-500/20 rounded-2xl p-8">
              <div className="flex items-center gap-3 mb-4">
                <Lock className="w-6 h-6 text-cyan-400" />
                <h4 className="text-lg font-semibold text-white">Open to Opportunities</h4>
              </div>
              <p className="text-gray-400 leading-relaxed">
                Interested in collaborating on embedded systems, IoT projects, or AI integration? I'm always open to discussing new ideas and opportunities. Let's build something amazing together!
              </p>
            </div>
          </motion.div>
        </div>
      </div>
    </section>
  );
};

// Footer Component
const Footer = () => {
  return (
    <footer className="py-8 border-t border-dark-border">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
        <div className="flex flex-col md:flex-row items-center justify-between gap-4">
          <div className="flex items-center gap-2 text-gray-400">
            <span>Made with</span>
            <Heart className="w-4 h-4 text-red-500" fill="currentColor" />
            <span>by</span>
            <span className="gradient-text font-semibold">@zacode123</span>
          </div>
          
          <p className="text-gray-500 text-sm">
            © {new Date().getFullYear()} Zahid Arman Ahmed. All rights reserved.
          </p>
          
          <a
            href="https://github.com/zacode123"
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center gap-2 text-gray-400 hover:text-cyan-400 transition-colors"
          >
            <Github className="w-5 h-5" />
            <span>Follow on GitHub</span>
          </a>
        </div>
      </div>
    </footer>
  );
};

// Main App Component
function App() {
  const [isDark, setIsDark] = useState(true);
  const [activeSection, setActiveSection] = useState('home');
  
  useEffect(() => {
    const handleScroll = () => {
      const sections = ['home', 'about', 'skills', 'projects', 'contribute', 'contact'];
      const scrollPos = window.scrollY + 100;
      
      for (const section of sections) {
        const element = document.getElementById(section);
        if (element) {
          const offsetTop = element.offsetTop;
          const offsetHeight = element.offsetHeight;
          
          if (scrollPos >= offsetTop && scrollPos < offsetTop + offsetHeight) {
            setActiveSection(section);
            break;
          }
        }
      }
    };
    
    window.addEventListener('scroll', handleScroll);
    return () => window.removeEventListener('scroll', handleScroll);
  }, []);
  
  const toggleTheme = () => {
    setIsDark(!isDark);
    document.documentElement.classList.toggle('light');
  };
  
  return (
    <div className={`min-h-screen transition-colors duration-300 ${isDark ? '' : 'light'}`} style={{ backgroundColor: isDark ? '#0a0a0f' : '#f8fafc' }}>
      {isDark && <ParticleBackground />}
      <Navigation isDark={isDark} toggleTheme={toggleTheme} activeSection={activeSection} />
      
      <main>
        <HeroSection />
        <AboutSection />
        <SkillsSection />
        <ProjectsSection />
        <ContributeSection />
        <ContactSection />
      </main>
      
      <Footer />
    </div>
  );
}

export default App;
