-- MySQL dump 10.13  Distrib 8.0.46, for Linux (aarch64)
--
-- Host: localhost    Database: NoDam_crawl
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
-- Table structure for table `crawl-result`
--

DROP TABLE IF EXISTS `crawl-result`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `crawl-result` (
  `source_id` bigint NOT NULL,
  `region` varchar(50) NOT NULL,
  `place_type` varchar(25) DEFAULT NULL,
  `recommend_weather_type` varchar(25) DEFAULT NULL,
  `recommend_season_type` varchar(25) DEFAULT NULL,
  `recommend_trip_theme_type` varchar(25) DEFAULT NULL,
  `price_type` varchar(20) DEFAULT NULL,
  `summary` varchar(500) DEFAULT NULL,
  `time` int DEFAULT NULL,
  PRIMARY KEY (`source_id`),
  KEY `idx_cresult_region` (`region`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;

--
-- Dumping data for table `crawl-result`
--

LOCK TABLES `crawl-result` WRITE;
/*!40000 ALTER TABLE `crawl-result` DISABLE KEYS */;
INSERT INTO `crawl-result` (`source_id`, `region`, `place_type`, `recommend_weather_type`, `recommend_season_type`, `recommend_trip_theme_type`, `price_type`, `summary`, `time`) VALUES (1,'jp-tokyo','SHOP',NULL,NULL,NULL,'CHEEP','넓은 매장과 주차장을 갖추고 신선식품부터 잡화까지 다양한 상품을 알뜰하게 쇼핑할 수 있는 대형 할인점',2),(3,'jp-tokyo','SHOP',NULL,NULL,'FOOD','CHEEP','저렴한 가격에 다양한 식료품과 자체 베이커리 빵, 가성비 좋은 반찬류를 알뜰하게 구매할 수 있는 디스카운트 슈퍼마켓.',1),(8,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','1접시 120엔부터 시작하는 신선한 초밥과 전용 레인 등 최신 자동화 시스템을 갖춘 가성비 높은 회전초밥 전문점입니다.',1),(21,'jp-tokyo','SIGHT','SUNNY',NULL,'HEALING','CHEEP','자연 지형을 살린 50여 가지의 다채로운 야외 장애물 코스와 바비큐를 즐기며 온 가족이 하루 종일 활동적인 시간을 보낼 수 있는 자연 체험형 운동 시설',4),(22,'jp-tokyo','SHOP',NULL,NULL,NULL,'CHEEP','다양한 식료품과 델리 메뉴를 합리적이고 저렴한 가격에 장볼 수 있는 디스카운트 슈퍼마켓입니다.',1),(28,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','터치패드 주문과 캡슐 뽑기(빅쿠라폰)의 재미를 곁들여 가성비 좋은 다양한 초밥을 즐길 수 있는 회전초밥 전문점',1),(37,'jp-tokyo','SHOP','RAINY',NULL,NULL,'NORMAL','JR 마치다역과 가까워 접근성이 좋고 최신 가전부터 오디오, 취미용품까지 다채로운 상품을 편리하게 쇼핑할 수 있는 대형 매장',1),(38,'jp-tokyo','HOTEL',NULL,NULL,'HEALING','NORMAL','마치다역 인근에 위치하여 접근성이 뛰어나며, 쾌적하고 넓은 객실과 다채로운 조식 뷔페를 즐기며 편안하게 휴식하기 좋은 호텔.',NULL),(43,'jp-tokyo','SHOP','RAINY',NULL,'FOOD','NORMAL','오다큐 마치다역과 직결되어 접근성이 우수하며, 지하 식품관(데파치카)의 다채로운 먹거리와 디저트, 쇼핑 및 식사를 편리하게 즐길 수 있는 백화점입니다.',1),(44,'jp-tokyo','SIGHT','SUNNY','SPRING','HEALING','CHEEP','풍부한 녹음과 물길 속에서 여유롭게 산책을 즐기고, 곳곳에 숨겨진 조각 작품과 특별한 포켓몬 맨홀을 찾아볼 수 있는 도심 속 힐링 공원.',2),(45,'jp-tokyo','SHOP',NULL,NULL,'FOOD','CHEEP','신선하고 저렴한 정육과 해산물, 푸짐한 도시락 등 가성비 높은 먹거리를 알차게 쇼핑할 수 있는 대형 마트',1),(47,'jp-tokyo','SHOP','RAINY',NULL,NULL,'CHEEP','마치다역 인근에서 트렌디하고 부담 없는 패션 브랜드와 로프트, 프랑프랑 등의 잡화 및 다채로운 식사를 한자리에서 즐기기 좋은 복합 쇼핑몰',2),(48,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','독서실 형태의 맛 집중 카운터에서 깊고 진한 돈코츠 라멘을 취향에 맞춰 24시간 편하게 즐길 수 있는 곳.',1),(55,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','매장에서 직접 끓여낸 진하고 깊은 돈코츠 쇼유 국물과 쫄깃한 특제 면발의 정통 이에케 라멘을 맛볼 수 있는 본점',1),(56,'jp-tokyo','SHOP',NULL,NULL,NULL,NULL,'신작 만화와 라노베, 다채로운 애니메이션 굿즈와 음반 등을 한곳에서 편리하게 둘러보고 쇼핑할 수 있는 2층 규모의 애니메이트 매장입니다.',NULL),(58,'jp-tokyo','SHOP',NULL,NULL,'FOOD','NORMAL','마치다의 명산품과 함께 홋카이도, 오키나와의 다채로운 특산품과 먹거리를 쇼핑하고 즐길 수 있는 복합 공간',1),(59,'jp-tokyo','SIGHT','SUNNY','SPRING','HEALING','CHEEP','학문의 신을 모시는 곳으로 화사한 매화와 고즈넉한 경내를 거닐며 조용히 힐링하기 좋은 신사',1),(60,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','진하면서도 깔끔한 육수와 쫄깃한 면발의 정통 이에케 라멘을 합리적인 가격에 맛볼 수 있는 마치다의 대표 라멘 명점.',1),(62,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','부드러운 차슈와 진한 돼지 육수에 취향껏 마늘과 야채 토핑을 듬뿍 올려 푸짐하게 즐기는 지로계 라멘 전문점',1),(67,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','엄선된 토종닭과 해산물 육수에 5가지 소금을 블렌딩하여 깊고 깔끔한 감칠맛을 자랑하는 시오라멘 명점.',1),(68,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','NORMAL','달콤하고 진한 특제 미소 육수에 고소하게 볶은 채소와 홋카이도 직송 꼬불꼬불한 계란면이 어우러진 크리미한 된장라멘을 맛볼 수 있는 곳',1),(72,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','다양한 토핑의 햄버그스테이크 디쉬와 개성 넘치는 사이드 메뉴를 편안하게 즐길 수 있는 패밀리 레스토랑.',1),(73,'jp-tokyo','SIGHT','SUNNY',NULL,'LANDMARK','CHEEP','3,000여 개의 폐타이어로 만든 거대한 공룡과 로봇 조형물, 다양한 이색 놀이기구를 즐길 수 있는 공원입니다.',1),(75,'jp-tokyo','SHOP',NULL,NULL,'FOOD','CHEEP','다양한 식료품과 가성비 뛰어난 수제 피자 및 도시락을 저렴하게 구매하기 좋은 할인 슈퍼마켓입니다.',1),(76,'jp-tokyo','RESTAURANT',NULL,NULL,'FOOD','CHEEP','부드럽고 깔끔한 비유화 수프와 친절한 접객으로 지로 라멘 입문자도 부담 없이 즐기기 좋은 곳',1),(78,'jp-tokyo','SHOP',NULL,NULL,NULL,'CHEEP','압도적인 저렴함과 뛰어난 가성비로 신선식품부터 도시락, 다양한 반찬류까지 알차게 장보기 좋은 대형 할인 슈퍼마켓.',1),(91,'jp-tokyo','SIGHT',NULL,'WINTER','HEALING',NULL,'액막이 기원과 신년 참배로 유명한 유서 깊은 사찰로, 고즈넉한 경내를 산책하며 마음의 안식을 얻기 좋은 곳',1),(92,'jp-tokyo','SHOP',NULL,NULL,NULL,NULL,'다양한 생활용품과 잡화류의 폭넓은 품목을 갖추고 있어 필요한 물품을 찾아 편리하게 쇼핑하기 좋은 대형 홈센터',NULL),(93,'jp-tokyo','HOTEL',NULL,NULL,'HEALING','CHEEP','하네다 공항 인근에 위치하여 8,000여 권의 만화책과 24시간 무료 카레 및 우동 서비스를 즐길 수 있는 가성비 호텔입니다.',NULL),(94,'jp-tokyo','HOTEL',NULL,NULL,NULL,'CHEEP','무료 공항 셔틀버스와 조식을 제공하여 이른 아침이나 늦은 밤 비행 일정 전후로 머물기 좋은 가성비 호텔',NULL),(95,'jp-tokyo','HOTEL',NULL,NULL,NULL,'CHEEP','하네다공항 인근에 위치해 무료 공항 셔틀을 운행하며 심야나 새벽 비행 시 머물기 좋은 깔끔한 호텔',NULL),(96,'jp-tokyo','SHOP',NULL,NULL,NULL,'CHEEP','가구와 일용품부터 가전, 식품까지 다채로운 상품을 저렴한 가격에 원스톱으로 쇼핑하기 좋은 대형 홈센터',2),(97,'jp-tokyo','SIGHT','SUNNY','SUMMER','HEALING','CHEEP','항공 및 여행 안전을 기원하며 비행기 모티브의 특별한 부적과 슈인초를 만날 수 있는 신사',1),(98,'jp-tokyo','SIGHT','SUNNY','SUMMER','HEALING','CHEEP','실제 증기기관차와 전차에 올라타 보고 무료 어린이 자전거 코스와 실내외 수영장까지 다채롭게 즐길 수 있는 가족 친화형 공원',2);
/*!40000 ALTER TABLE `crawl-result` ENABLE KEYS */;
UNLOCK TABLES;
/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */;

-- Dump completed on 2026-09-04  3:32:36
