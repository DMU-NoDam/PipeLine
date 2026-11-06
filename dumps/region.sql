-- MySQL dump 10.13  Distrib 8.0.46, for Linux (aarch64)
--
-- Host: localhost    Database: NoDam
-- ------------------------------------------------------
-- Server version	8.0.46

/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */;
/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */;
/*!50503 SET NAMES utf8mb4 */;
/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */;
/*!40103 SET TIME_ZONE='+00:00' */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */;

--
-- Table structure for table `region`
--

DROP TABLE IF EXISTS `region`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `region` (
  `lat` double DEFAULT NULL,
  `lon` double DEFAULT NULL,
  `id` bigint NOT NULL AUTO_INCREMENT,
  `super_id` bigint DEFAULT NULL,
  `code` varchar(15) NOT NULL,
  `name` varchar(255) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `FK9gfnyhv4xb902fe9jiuad22fb` (`super_id`),
  CONSTRAINT `FK9gfnyhv4xb902fe9jiuad22fb` FOREIGN KEY (`super_id`) REFERENCES `region` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=10000 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Dumping data for table `region`
--

LOCK TABLES `region` WRITE;
/*!40000 ALTER TABLE `region` DISABLE KEYS */;
INSERT INTO `region` VALUES (35.6895,139.6917,1,2,'jp-tokyo','도쿄'),(35.8825,139.6398,2,NULL,'jp-non','광동'),(34.6937,135.5023,3,NULL,'jp-osaka','오사카'),(33.5902,130.4017,4,NULL,'jp-fukuoka','후쿠오카'),(43.0618,141.3545,5,NULL,'jp-sapporo','삿포로'),(26.2124,127.6792,6,NULL,'OKI','오키나와'),(35.4439,139.6382,7,2,'jp-yokohama','요코하마'),(35.3197,139.5525,8,2,'jp-kamakura','가마쿠라'),(36.7198,139.6982,9,2,'jp-nikko','닛코'),(35.1894,139.0247,10,2,'jp-hakone','하코네'),(35.6073,140.1064,11,2,'jp-chiba','치바'),(35.8857,139.6682,12,2,'jp-saitama','사이타마'),(36.5,127.5,9999,NULL,'kr','대한민국');
/*!40000 ALTER TABLE `region` ENABLE KEYS */;
UNLOCK TABLES;
/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */;

-- Dump completed on 2026-08-29  5:07:19
